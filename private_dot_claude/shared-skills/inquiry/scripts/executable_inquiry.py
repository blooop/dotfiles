#!/usr/bin/env python3
"""inquiry: a ledger of claims where only a checker can mark a claim true or false.

An inquiry is one append-only JSONL file. You add claims (hypotheses), evidence pointers and
moves. Only `inquiry check` changes a claim's status, and only from a checker's verdict: a regex
hit in a file, a command's exit code, or a person's answer at a terminal. A refuted claim reopens
every claim that depends on it. `inquiry end answer` needs the answer and all its premises
supported; otherwise end with `abstain` or `limits`. The report lists only what a checker
established as found, and everything else as not known.

Ideas from "The Age of Reasoning" (Metis Reasoning, 2026): an explicit epistemic state, a
judgment system apart from the reasoner, revision cascades, and answer / abstain / limits.

Ledger: --ledger PATH, else $INQUIRY_LEDGER, else <root>/.inquiry/ledger.jsonl, where <root> is
the git top level of the working directory, or the working directory. Relative file paths and
commands in checks resolve against the root recorded by `inquiry new`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

END_STATES = ("answer", "abstain", "limits")
VERDICTS = ("supported", "refuted", "inconclusive")
# Checkers that verify re-runs by default: cheap and deterministic.
RERUN_DEFAULT = {"grep"}


class GateError(Exception):
    """The gate refused an operation."""


# -- checkers ---------------------------------------------------------------------------------
# Each takes its args and the inquiry root and returns {"verdict", "detail"}. A checker reads the
# evidence itself; it never takes the agent's word for what the evidence says.


def _path(root: Path, rel: str) -> Path:
    p = Path(rel).expanduser()
    return p if p.is_absolute() else root / p


def check_grep(args: dict, root: Path) -> dict:
    """file, pattern (Python regex), mode support|refute.

    A hit supports (or, with mode refute, refutes) the claim and cites the line. No hit is
    inconclusive: absence from a file is weak evidence.
    """
    f = _path(root, args["file"])
    if not f.is_file():
        return {"verdict": "inconclusive", "detail": f"no file {args['file']}"}
    rx = re.compile(args["pattern"])
    hit = "refuted" if args.get("mode") == "refute" else "supported"
    for n, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
        if rx.search(line):
            return {"verdict": hit, "detail": f"{args['file']}:{n}: {line.strip()[:240]}"}
    return {"verdict": "inconclusive", "detail": f"no line in {args['file']} matches /{args['pattern']}/"}


def check_cmd(args: dict, root: Path) -> dict:
    """run (shell command), expect pass|fail|mixed, runs N, pattern (regex on the output), timeout.

    One run "passes" when it exits 0 and, if a pattern is given, its output matches the pattern.
    expect pass/fail: every run as expected supports, every run the opposite way refutes, a mix
    is inconclusive (it names the counts: a flaky result). expect mixed: both outcomes seen
    supports; one outcome only is inconclusive, since more runs could still show the other.
    """
    runs, expect = int(args.get("runs", 1)), args.get("expect", "pass")
    if expect not in ("pass", "fail", "mixed"):
        raise ValueError("expect must be pass, fail or mixed")
    rx = re.compile(args["pattern"]) if args.get("pattern") else None
    passed, tail = 0, ""
    for _ in range(runs):
        try:
            p = subprocess.run(args["run"], shell=True, cwd=root, capture_output=True, text=True,
                               timeout=float(args.get("timeout", 600)))
            out = p.stdout + p.stderr
            ok = p.returncode == 0 and (rx is None or rx.search(out) is not None)
            tail = f"exit {p.returncode}: " + " | ".join(out.strip().splitlines()[-3:])[:240]
        except subprocess.TimeoutExpired:
            ok, tail = False, "timed out"
        passed += ok
    failed = runs - passed
    counts = f"{passed} pass, {failed} fail of {runs}; last {tail}"
    if expect == "mixed":
        return {"verdict": "supported" if passed and failed else "inconclusive", "detail": counts}
    want, other = (passed, failed) if expect == "pass" else (failed, passed)
    verdict = "supported" if want == runs else "refuted" if other == runs else "inconclusive"
    return {"verdict": verdict, "detail": counts}


def check_human(args: dict, root: Path) -> dict:
    """question. Asks at the controlling terminal; with no terminal it is inconclusive.

    An agent's shell has no terminal, so the person runs it (in Claude Code: `! inquiry check ...`).
    """
    try:
        tty = open("/dev/tty", "r+")
    except OSError:
        return {"verdict": "inconclusive", "detail": "no terminal: a person must run this check"}
    with tty:
        tty.write(f"{args['question']}\n[y = true / n = false / anything else = not sure] ")
        tty.flush()
        a = tty.readline().strip().lower()
    verdict = {"y": "supported", "n": "refuted"}.get(a, "inconclusive")
    return {"verdict": verdict, "detail": f"a person answered '{a}' at the terminal"}


CHECKERS = {"grep": check_grep, "cmd": check_cmd, "human": check_human}


def run_checker(name: str, args: dict, root: Path) -> dict:
    fn = CHECKERS.get(name)
    if fn is None:
        raise GateError(f"unknown checker {name}; use one of {sorted(CHECKERS)}")
    try:
        return fn(args, root)
    except (KeyError, ValueError, re.error) as e:
        return {"verdict": "inconclusive", "detail": f"bad arguments for {name}: {e}"}


# -- ledger -----------------------------------------------------------------------------------


@dataclass
class Claim:
    id: str
    text: str
    depends_on: list[str] = field(default_factory=list)
    status: str = "open"
    because: str = ""
    evidence: list[dict] = field(default_factory=list)


@dataclass
class State:
    question: str = ""
    root: str = ""
    budget: int = 0
    claims: dict[str, Claim] = field(default_factory=dict)
    moves: list[dict] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)
    end: dict | None = None


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)

    def _records(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(x) for x in self.path.read_text().splitlines() if x.strip()]

    def _append(self, rec: dict) -> dict:
        rec = {"seq": len(self._records()), "ts": round(time.time(), 3), **rec}
        with self.path.open("a") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
        return rec

    def state(self) -> State:
        s = State()
        for r in self._records():
            t = r["t"]
            if t == "new":
                s.question, s.root, s.budget = r["question"], r["root"], r.get("budget", 0)
            elif t == "claim":
                s.claims[r["id"]] = Claim(r["id"], r["text"], list(r.get("depends_on", [])))
            elif t == "evidence":
                s.claims[r["claim"]].evidence.append({"kind": r["kind"], "ref": r["ref"]})
            elif t == "move":
                s.moves.append(r)
            elif t == "check":
                s.checks.append(r)
            elif t == "status":
                c = s.claims[r["claim"]]
                c.status, c.because = r["status"], r.get("because", "")
            elif t == "end":
                s.end = r
        return s

    @property
    def root(self) -> Path:
        return Path(self.state().root)

    # agent operations

    def new(self, question: str, root: Path, budget: int) -> Path | None:
        """Start an inquiry. An ended one is moved aside; an open one is refused."""
        archived = None
        if self._records():
            if not self.state().end:
                raise GateError(f"an inquiry is open in {self.path}; end it first")
            archived = self.path.with_name(f"{time.strftime('%Y%m%d-%H%M%S')}.jsonl")
            self.path.rename(archived)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._append({"t": "new", "question": question, "root": str(Path(root).resolve()),
                      "budget": budget})
        return archived

    def claim(self, text: str, depends_on: list[str] | None = None) -> str:
        s = self._live()
        for d in depends_on or []:
            self._claim(s, d)
        cid = f"C{len(s.claims) + 1}"
        self._append({"t": "claim", "id": cid, "text": text, "depends_on": depends_on or []})
        return cid

    def evidence(self, cid: str, kind: str, ref: str) -> None:
        """A pointer the agent offers. It never changes a status."""
        self._claim(self._live(), cid)
        self._append({"t": "evidence", "claim": cid, "kind": kind, "ref": ref})

    def move(self, text: str, splits: list[str] | None = None, cost: str = "") -> None:
        """Record the next move and the claims it should tell apart."""
        s = self._live()
        if len(s.moves) >= s.budget > 0:
            raise GateError(f"the budget of {s.budget} moves is spent; end with limits or abstain")
        for c in splits or []:
            self._claim(s, c)
        self._append({"t": "move", "text": text, "splits": splits or [], "cost": cost})

    def check(self, cid: str, checker: str, args: dict) -> dict:
        """Run a checker. Its verdict, not the agent, sets the status."""
        s = self._live()
        self._claim(s, cid)
        result = run_checker(checker, args, Path(s.root))
        rec = self._append({"t": "check", "claim": cid, "checker": checker, "args": args, **result})
        if result["verdict"] in ("supported", "refuted"):
            self._set_status(cid, result["verdict"], f"check#{rec['seq']}")
        return result

    def end(self, state: str, answer: str | None, next_move: str) -> None:
        s = self._live()
        if state not in END_STATES:
            raise GateError(f"the end state must be one of {END_STATES}")
        if not next_move.strip():
            raise GateError("name the next best move")
        if state == "answer":
            if not answer:
                raise GateError("an answer names the claim that answers the question")
            self._require_supported(s, answer, set())
        self._append({"t": "end", "state": state, "answer": answer, "next": next_move})

    # gate internals

    def _live(self) -> State:
        s = self.state()
        if not s.question:
            raise GateError("no inquiry here: run inquiry new \"<question>\" first")
        if s.end:
            raise GateError("this inquiry has ended: start a new one")
        return s

    @staticmethod
    def _claim(s: State, cid: str) -> Claim:
        if cid not in s.claims:
            raise GateError(f"unknown claim {cid}")
        return s.claims[cid]

    def _require_supported(self, s: State, cid: str, seen: set[str]) -> None:
        c = self._claim(s, cid)
        if c.status != "supported":
            raise GateError(f"{cid} is {c.status}, not supported by a checker; end with limits or abstain")
        for d in c.depends_on:
            if d not in seen:
                seen.add(d)
                self._require_supported(s, d, seen)

    def _set_status(self, cid: str, status: str, because: str) -> None:
        self._append({"t": "status", "claim": cid, "status": status, "because": because})
        if status == "refuted":
            self._cascade(cid, because)

    def _cascade(self, refuted: str, because: str) -> None:
        for c in self.state().claims.values():
            if refuted in c.depends_on and c.status == "supported":
                self._append({"t": "status", "claim": c.id, "status": "open",
                              "because": f"reopened: premise {refuted} refuted ({because})"})
                self._cascade(c.id, because)

    # outputs

    def report(self) -> str:
        s = self.state()
        end = s.end or {"state": "not ended", "answer": None, "next": ""}
        out = [f"# Inquiry: {s.question}", "", f"End state: **{end['state']}**"]
        if end.get("answer"):
            out.append(f"Answer: {end['answer']}: {s.claims[end['answer']].text}")
        out.append("")
        for title, status in (("Established (a checker supports it)", "supported"),
                              ("Refuted", "refuted"), ("Not known (open)", "open")):
            rows = [c for c in s.claims.values() if c.status == status]
            out.append(f"## {title}")
            out += ["- none"] if not rows else []
            for c in rows:
                dep = f" (depends on {', '.join(c.depends_on)})" if c.depends_on else ""
                out.append(f"- {c.id}: {c.text}{dep}")
                out += [f"  - {k['checker']}: {k['detail']}" for k in s.checks
                        if k["claim"] == c.id and k["verdict"] == status]
            out.append("")
        out.append(f"Next move: {end['next'] or 'none given'}")
        out.append(f"Moves used: {len(s.moves)} of {s.budget or 'no'} budget; checks run: {len(s.checks)}")
        return "\n".join(out)

    def verify(self, rerun: set[str] | None = None) -> list[str]:
        """Check that each status follows a check and that no record was removed or edited in
        place, and re-run the checks whose checker is in `rerun` (default: grep only)."""
        rerun = RERUN_DEFAULT if rerun is None else rerun
        problems, records = [], self._records()
        by_seq = {r["seq"]: r for r in records}
        root = Path(next((r["root"] for r in records if r["t"] == "new"), "."))
        for r in records:
            if r["t"] == "check" and r["checker"] in rerun:
                again = run_checker(r["checker"], r["args"], root)
                if again["verdict"] != r["verdict"]:
                    problems.append(f"check#{r['seq']} said {r['verdict']}; it now says {again['verdict']}")
            if r["t"] == "status":
                m = re.search(r"check#(\d+)", r.get("because", ""))
                src = by_seq.get(int(m.group(1))) if m else None
                if src is None or src["t"] != "check" or src["seq"] >= r["seq"]:
                    problems.append(f"status#{r['seq']} has no check record before it")
        if [r["seq"] for r in records] != list(range(len(records))):
            problems.append("the record sequence has a gap: the file was edited")
        return problems


# -- CLI --------------------------------------------------------------------------------------


def find_root(cwd: Path) -> Path:
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                             capture_output=True, text=True, check=True).stdout.strip()
        return Path(top)
    except (OSError, subprocess.CalledProcessError):
        return cwd


def exclude_from_git(root: Path) -> None:
    """Keep .inquiry/ out of `git status` without touching a tracked file."""
    try:
        gitdir = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=root,
                                capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return
    ex = (root / gitdir / "info" / "exclude")
    ex.parent.mkdir(parents=True, exist_ok=True)
    lines = ex.read_text().splitlines() if ex.exists() else []
    if ".inquiry/" not in lines:
        ex.write_text("\n".join(lines + [".inquiry/"]) + "\n")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="inquiry", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--ledger", help="ledger file (default: $INQUIRY_LEDGER or <root>/.inquiry/ledger.jsonl)")
    sub = p.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new", help="start an inquiry into one question")
    n.add_argument("question")
    n.add_argument("--budget", type=int, default=12, help="most moves (0 = no limit)")
    c = sub.add_parser("claim", help="add a hypothesis or claim; it starts open")
    c.add_argument("text")
    c.add_argument("--depends-on", nargs="*", default=[], metavar="ID")
    e = sub.add_parser("evidence", help="attach a pointer to evidence (it changes no status)")
    e.add_argument("claim")
    e.add_argument("kind", help="log, file, url, run, ...")
    e.add_argument("ref")
    m = sub.add_parser("move", help="record the next move and the claims it tells apart")
    m.add_argument("text")
    m.add_argument("--splits", nargs="*", default=[], metavar="ID")
    m.add_argument("--cost", default="", help="what the move costs: seconds, minutes, a person")
    k = sub.add_parser("check", help="run a checker on a claim; only this changes a status")
    k.add_argument("claim")
    ks = k.add_subparsers(dest="checker", required=True)
    g = ks.add_parser("grep", help="a regex hit in a file supports (or --refute refutes) the claim")
    g.add_argument("--file", required=True)
    g.add_argument("--pattern", required=True)
    g.add_argument("--refute", action="store_true")
    r = ks.add_parser("cmd", help="a command's exit code over N runs decides the claim")
    r.add_argument("--run", required=True, help="shell command, run in the inquiry root")
    r.add_argument("--expect", choices=["pass", "fail", "mixed"], default="pass")
    r.add_argument("--runs", type=int, default=1)
    r.add_argument("--pattern", help="a run passes only if its output also matches this regex")
    r.add_argument("--timeout", type=float, default=600)
    h = ks.add_parser("human", help="a person answers y/n at the terminal")
    h.add_argument("--question", required=True)
    d = sub.add_parser("end", help="end with answer, abstain or limits")
    d.add_argument("state", choices=END_STATES)
    d.add_argument("--answer", metavar="ID")
    d.add_argument("--next", required=True, dest="next_move", help="the next best move")
    sub.add_parser("status", help="print each claim and its status")
    sub.add_parser("report", help="print the report built from the ledger")
    sub.add_parser("path", help="print the ledger path")
    v = sub.add_parser("verify", help="check the ledger's integrity and re-run grep checks")
    v.add_argument("--rerun", nargs="*", default=None, metavar="CHECKER",
                   help="checkers to re-run (default: grep); `--rerun grep cmd` re-runs commands too")
    a = p.parse_args(argv)

    root = find_root(Path.cwd())
    path = Path(a.ledger or os.environ.get("INQUIRY_LEDGER") or root / ".inquiry" / "ledger.jsonl")
    led = Ledger(path)
    try:
        if a.cmd == "new":
            archived = led.new(a.question, root, a.budget)
            if not (a.ledger or os.environ.get("INQUIRY_LEDGER")):
                exclude_from_git(root)
            print(f"ledger: {path}" + (f" (the last inquiry moved to {archived.name})" if archived else ""))
        elif a.cmd == "claim":
            print(led.claim(a.text, a.depends_on))
        elif a.cmd == "evidence":
            led.evidence(a.claim, a.kind, a.ref)
        elif a.cmd == "move":
            led.move(a.text, a.splits, a.cost)
        elif a.cmd == "check":
            args = {k: v for k, v in vars(a).items()
                    if k not in ("ledger", "cmd", "claim", "checker", "refute") and v is not None}
            if a.checker == "grep":
                args["mode"] = "refute" if a.refute else "support"
            res = led.check(a.claim, a.checker, args)
            print(f"{res['verdict']}: {res['detail']}")
        elif a.cmd == "end":
            led.end(a.state, a.answer, a.next_move)
        elif a.cmd == "status":
            for cl in led.state().claims.values():
                print(f"{cl.id} [{cl.status}] {cl.text}")
        elif a.cmd == "report":
            print(led.report())
        elif a.cmd == "path":
            print(path)
        elif a.cmd == "verify":
            probs = led.verify(set(a.rerun) if a.rerun is not None else None)
            print("\n".join(probs) or "ok")
            return 1 if probs else 0
    except GateError as err:
        print(f"refused: {err}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
