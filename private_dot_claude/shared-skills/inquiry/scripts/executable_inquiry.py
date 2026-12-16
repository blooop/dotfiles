#!/usr/bin/env python3
"""inquiry: a ledger of claims where only a checker can mark a claim true or false.

An inquiry is one append-only JSONL file. You add claims (hypotheses), evidence pointers and
moves. Only `inquiry check` changes a claim's status, and only from a checker's verdict: a regex
hit in a file, a command's exit code, or a person's answer at a terminal. A refuted claim reopens
every claim that depends on it. `inquiry end answer` needs the answer and all its premises
supported; otherwise end with `abstain` or `limits`. The report lists only what a checker
established as found, and everything else as not known.

`inquiry loop` runs two roles as `claude -p` turns that share only the ledger: an investigator,
and a refuter in a fresh context that tries to break the proposed answer. In such a ledger
`end answer` is held until a refuter turn after the last status change found nothing. The loop
signs each turn record with a key the roles do not get, so `verify` catches a forged pass.

Ideas from "The Age of Reasoning" (Metis Reasoning, 2026): an explicit epistemic state, a
judgment system apart from the reasoner, revision cascades, and answer / abstain / limits.

Ledger: --ledger PATH, else $INQUIRY_LEDGER, else <root>/.inquiry/ledger.jsonl, where <root> is
the git top level of the working directory, or the working directory. Relative file paths and
commands in checks resolve against the root recorded by `inquiry new`.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

END_STATES = ("answer", "abstain", "limits")
VERDICTS = ("supported", "refuted", "inconclusive")
# Checkers that verify re-runs by default: cheap and deterministic.
RERUN_DEFAULT = {"grep"}


class GateError(Exception):
    """The gate refused an operation."""


class Held(GateError):
    """The answer is supported, but no refuter turn has passed it yet. It is kept as a proposal."""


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
    by: str = ""


@dataclass
class State:
    question: str = ""
    root: str = ""
    budget: int = 0
    claims: dict[str, Claim] = field(default_factory=dict)
    moves: list[dict] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)
    end: dict | None = None
    refuter: bool = False        # `end answer` needs a clean refuter turn
    turn: dict | None = None     # the open turn's start record
    proposal: dict | None = None  # the last held answer
    last_status: int = -1        # seq of the last status record
    clean_pass: int = -1         # seq of the last refuter turn end that found nothing
    refuter_turns: int = 0

    @property
    def passed(self) -> bool:
        """A refuter turn after the last status change found nothing."""
        return self.clean_pass > self.last_status


def _mac(key: bytes, before: bytes, rec: dict) -> str:
    """Sign a record together with every ledger byte before it."""
    body = json.dumps({k: v for k, v in rec.items() if k != "mac"}, sort_keys=True).encode()
    return hmac.new(key, before + body, hashlib.sha256).hexdigest()


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)

    def _records(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(x) for x in self.path.read_text().splitlines() if x.strip()]

    def _append(self, rec: dict, key: bytes | None = None) -> dict:
        records = self._records()
        rec = {"seq": len(records), "ts": round(time.time(), 3), **rec}
        turns = [r for r in records if r["t"] == "turn"]
        if rec["t"] != "turn" and turns and turns[-1]["event"] == "start":
            rec["by"] = turns[-1]["role"]
        if key is not None:
            rec["mac"] = _mac(key, self.path.read_bytes(), rec)
        with self.path.open("a") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
        return rec

    def state(self) -> State:
        s = State()
        for r in self._records():
            t = r["t"]
            if t == "new":
                s.question, s.root, s.budget = r["question"], r["root"], r.get("budget", 0)
                s.refuter = bool(r.get("refuter"))
            elif t == "claim":
                s.claims[r["id"]] = Claim(r["id"], r["text"], list(r.get("depends_on", [])),
                                          by=r.get("by", ""))
            elif t == "evidence":
                s.claims[r["claim"]].evidence.append({"kind": r["kind"], "ref": r["ref"]})
            elif t == "move":
                s.moves.append(r)
            elif t == "check":
                s.checks.append(r)
            elif t == "status":
                c = s.claims[r["claim"]]
                c.status, c.because = r["status"], r.get("because", "")
                s.last_status = r["seq"]
            elif t == "propose":
                s.proposal = r
            elif t == "turn":
                s.turn = r if r["event"] == "start" else None
                if r["event"] == "end" and r["role"] == "refuter":
                    s.refuter_turns += 1
                    if r.get("found") == 0 and not r.get("aborted"):
                        s.clean_pass = r["seq"]
            elif t == "end":
                s.end = r
        return s

    @property
    def root(self) -> Path:
        return Path(self.state().root)

    # agent operations

    def new(self, question: str, root: Path, budget: int, refuter: bool = False) -> Path | None:
        """Start an inquiry. An ended one is moved aside; an open one is refused.

        With refuter=True, `end answer` is held until a refuter turn finds nothing."""
        archived = None
        if self._records():
            if not self.state().end:
                raise GateError(f"an inquiry is open in {self.path}; end it first")
            archived = self.path.with_name(f"{time.strftime('%Y%m%d-%H%M%S')}.jsonl")
            self.path.rename(archived)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._append({"t": "new", "question": question, "root": str(Path(root).resolve()),
                      "budget": budget, **({"refuter": True} if refuter else {})})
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
        if s.turn and s.turn["role"] == "refuter":
            raise GateError("the refuter cannot end the inquiry; add a claim or run a check")
        if not next_move.strip():
            raise GateError("name the next best move")
        if state == "answer":
            if not answer:
                raise GateError("an answer names the claim that answers the question")
            self._require_supported(s, answer, set())
            if s.refuter and not s.passed:
                self._append({"t": "propose", "answer": answer, "next": next_move})
                raise Held(f"{answer} is supported. A refuter now takes one turn to try to break "
                           "it. If it finds nothing, the inquiry ends with this answer and your "
                           "report is the final report. If it finds something, you get another "
                           "turn. So run no more commands, write your final report now for the "
                           f"end state `answer` ({answer}), and stop.")
        self._append({"t": "end", "state": state, "answer": answer, "next": next_move})

    # loop operations: only the loop driver holds the key, so a role cannot make these records

    def turn_start(self, role: str, key: bytes) -> None:
        s = self._live()
        if s.turn:
            raise GateError(f"a {s.turn['role']} turn is open")
        self._append({"t": "turn", "event": "start", "role": role}, key)

    def turn_end(self, key: bytes, aborted: bool = False) -> int:
        """Close the open turn. Returns what it found: the claims it added plus the statuses
        that changed. The ledger counts this; the role does not report it. A turn that did not
        run to its end is `aborted`, and it is never a pass."""
        s = self._live()
        if not s.turn:
            raise GateError("no turn is open")
        found = self._found(self._records(), s.turn["seq"])
        self._append({"t": "turn", "event": "end", "role": s.turn["role"], "found": found,
                      **({"aborted": True} if aborted else {})}, key)
        return found

    @staticmethod
    def _found(records: list[dict], start_seq: int) -> int:
        """New claims, plus the claims whose status is not what it was at the start."""
        before, after = {}, {}
        for r in records:
            if r["t"] == "status":
                (before if r["seq"] <= start_seq else after)[r["claim"]] = r["status"]
        changed = sum(before.get(c, "open") != st for c, st in after.items())
        return changed + sum(r["t"] == "claim" for r in records[start_seq + 1:])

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
                dep += f" (added by the {c.by})" if c.by else ""
                out.append(f"- {c.id}: {c.text}{dep}")
                out += [f"  - {k['checker']}: {k['detail']}" for k in s.checks
                        if k["claim"] == c.id and k["verdict"] == status]
            out.append("")
        out.append(f"Next move: {end['next'] or 'none given'}")
        out.append(f"Moves used: {len(s.moves)} of {s.budget or 'no'} budget; checks run: {len(s.checks)}")
        if s.refuter:
            out.append(f"Refuter turns: {s.refuter_turns}; the last one "
                       + ("found nothing" if s.passed else "did not clear the answer"))
        return "\n".join(out)

    def verify(self, rerun: set[str] | None = None, key: bytes | None = None) -> list[str]:
        """Check that each status follows a check and that no record was removed or edited in
        place, and re-run the checks whose checker is in `rerun` (default: grep only). With the
        loop's key, check that the loop wrote each turn record and that an answer had its pass."""
        rerun = RERUN_DEFAULT if rerun is None else rerun
        problems, records = [], self._records()
        problems += self._verify_turns(records, key)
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

    def _verify_turns(self, records: list[dict], key: bytes | None) -> list[str]:
        problems, before, start, last_status, clean = [], b"", None, -1, -1
        if key is None and any(r["t"] == "turn" for r in records):
            problems.append("the turn records need the loop's key to verify (--key-file)")
        lines = [x for x in self.path.read_bytes().splitlines(keepends=True) if x.strip()]
        for line, r in zip(lines, records):
            if r["t"] == "status":
                last_status = r["seq"]
            elif r["t"] == "turn":
                ok = key is None or hmac.compare_digest(r.get("mac", ""), _mac(key, before, r))
                if r["event"] == "start":
                    start = r["seq"]
                elif start is None or r.get("found") != self._found(records[:r["seq"]], start):
                    ok, start = False, None
                else:
                    start = None
                if not ok:
                    problems.append(f"turn#{r['seq']} was not written by the loop, or the ledger "
                                    "before it changed: forged or edited")
                elif r["event"] == "end" and r["role"] == "refuter" and r["found"] == 0 \
                        and not r.get("aborted"):
                    clean = r["seq"]
            elif r["t"] == "end" and r["state"] == "answer" and clean <= last_status \
                    and any(x.get("refuter") for x in records if x["t"] == "new"):
                problems.append(f"end#{r['seq']} is an answer with no clean refuter turn after "
                                "the last status change")
            before += line
        return problems


# -- loop -------------------------------------------------------------------------------------
# Two roles take turns as `claude -p` runs. The ledger is the only channel between them: the
# refuter gets the ledger and the evidence, never the investigator's transcript or its report.

INVESTIGATOR = """You investigate this question: {question}
{context}
Keep an inquiry ledger with the tool `{tool}` (run `{tool} --help`). The ledger is already
started. It has a gate: only a checker can mark a claim supported or refuted.

1. Write each hypothesis as a claim: `{tool} claim "<text>" [--depends-on C1 ...]`.
2. Before each step, record the move and the claims it can tell apart:
   `{tool} move "<what you will do>" --splits C1 C2 --cost "<cost>"`. Pick the cheapest move
   that tells the open claims apart.
3. Test a claim with a checker:
   `{tool} check C1 grep --file <file> --pattern "<python regex>" [--refute]`, or
   `{tool} check C1 cmd --run "<shell command>" [--expect fail] [--pattern "<regex>"]`.
   A grep miss is inconclusive, not refuted.
4. End with `{tool} end answer --answer C<n> --next "<next move>"` when the claim and its
   premises are supported. Otherwise `{tool} end limits --next "..."` (the next move needs
   access or data you do not have) or `{tool} end abstain --next "..."`.
5. Run `{tool} report` and write your final message from it: supported claims are findings,
   with the checker's citation; open claims are "not known". Follow what `{tool} end` prints.
"""

REFUTER = """You are the refuter in an inquiry into this question: {question}
{context}
Another agent, the investigator, keeps a ledger of claims and wants to end with the answer
{answer}. You have not seen its work: you have the ledger below and the same evidence. Your job
is to try to break the answer. Do not confirm it, and do not repeat its checks.

The ledger now:
<<<
{report}
>>>
The proposed answer is {answer}; the proposed next move is: {next}

A checker only shows that a line is in a file or that a command passed. It does not show that
the claim follows. So read the evidence yourself and look for:
- an earlier or quieter fault, of which the answer is only a symptom;
- evidence that the answer's error was harmless: retried, passed later, or also present in a
  run that worked;
- a second, independent fault that the answer leaves out;
- a claim that says more than the cited line shows, or that this evidence cannot show at all.

Work the ledger with the tool `{tool}` (run `{tool} --help`):
- Add a rival or an objection as a claim: `{tool} claim "<text>"`. Say which claim it is
  against.
- Test it: `{tool} check <id> grep --file <file> --pattern "<python regex>"`, with `--refute`
  on a supported claim when a line shows the opposite, or
  `{tool} check <id> cmd --run "<shell command>"`.
- You cannot set a status and you cannot end the inquiry. Only a checker sets a status.
- Add a claim only for a real finding that changes the answer or what the report may state as
  established. Do not restate a claim that is in the ledger. If you find nothing, add nothing.
- Stay short: at most {moves} commands to read the evidence, and at most 4 checks.

End with one line: `REFUTER: nothing found`, or `REFUTER: found <claim ids>`.
"""

FOLLOWUP = """A refuter took a turn on the ledger. It had only the ledger and the evidence, and
it tried to break your answer. It changed the ledger:
{changes}

Run `{tool} status`. Weigh each new record against the evidence: the refuter can be wrong, and
so can you. Make more checks if they can settle it. Then end again with `{tool} end answer`,
`{tool} end limits` or `{tool} end abstain`, and write your complete final report again from
`{tool} report`. State as established only what still holds."""

CONTINUED = """You investigate this question: {question}
{context}
The inquiry ledger is kept with the tool `{tool}` (run `{tool} --help`). It has a gate: only a
checker can mark a claim supported or refuted. Your earlier turn ended with this report:
<<<
{report}
>>>

{followup}
Keep the format of the report above.
"""

NUDGE = """The inquiry has not ended. End it now with `{tool} end answer`, `{tool} end limits` or
`{tool} end abstain`, then write your complete final report from `{tool} report`."""

SPENT = """No refuter turns are left, and the answer did not pass one. `{tool} end answer` stays
refused. End now with `{tool} end limits` or `{tool} end abstain`, and name the next best move.
Then write your complete final report again from `{tool} report`: the claims the refuter put in
doubt are "not known"."""


@dataclass
class Prompts:
    question: str
    context: str = ""   # the setting, given to both roles
    tool: str = "inquiry"
    investigator_text: str = ""  # replaces the built-in investigator prompt
    refuter_moves: int = 8

    def investigator(self) -> str:
        return self.investigator_text or INVESTIGATOR.format(
            question=self.question, context=self.context, tool=self.tool)

    def refuter(self, led: "Ledger", proposal: dict) -> str:
        return REFUTER.format(question=self.question, context=self.context, tool=self.tool,
                              report=led.report(), answer=proposal["answer"],
                              next=proposal["next"], moves=self.refuter_moves)

    def followup(self, records: list[dict]) -> str:
        rows = []
        for r in records:
            if r["t"] == "claim":
                rows.append(f"- new claim {r['id']}: {r['text']}")
            elif r["t"] == "check":
                rows.append(f"- check on {r['claim']} ({r['checker']}): {r['verdict']}: {r['detail']}")
            elif r["t"] == "status":
                rows.append(f"- {r['claim']} is now {r['status']} ({r.get('because', '')})")
        return FOLLOWUP.format(changes="\n".join(rows) or "- nothing", tool=self.tool)

    def continued(self, report: str, followup: str) -> str:
        """The first investigator turn of a continued loop: a fresh session, so it gets the
        report of the turn that proposed the answer."""
        return CONTINUED.format(question=self.question, context=self.context, tool=self.tool,
                                report=report, followup=followup)


def run_loop(led: "Ledger", key: bytes, prompts: Prompts, run_turn, max_rounds: int = 2,
             report: str | None = None) -> dict:
    """Run the roles in turn until the inquiry ends.

    run_turn(role, prompt, resume) runs one turn and returns the role's final message. The
    investigator keeps its context between turns (resume=True); each refuter turn is fresh.
    A refuter turn that found nothing ends the inquiry with the held answer. After
    `max_rounds` refuter turns without a pass, the investigator must end without an answer.

    With `report`, the ledger already holds a proposal and the loop starts at the refuter; the
    first investigator turn is then a fresh session that gets this report.
    """
    ran = report is None  # an investigator session exists to resume
    if ran:
        report = run_turn("investigator", prompts.investigator(), False)
    rounds, nudged = 0, False
    while True:
        s = led.state()
        prop = s.proposal if s.proposal and s.proposal["seq"] > s.last_status else None
        if s.end:
            break
        if prop is None:  # it stopped with no end and no held answer
            if nudged:
                break
            nudged = True
            report = run_turn("investigator", NUDGE.format(tool=prompts.tool), True)
            continue
        if rounds >= max_rounds:
            report = run_turn("investigator", SPENT.format(tool=prompts.tool), True)
            break
        rounds += 1
        led.turn_start("refuter", key)
        mark = len(led._records())
        try:
            run_turn("refuter", prompts.refuter(led, prop), False)
        except BaseException:
            led.turn_end(key, aborted=True)
            raise
        found = led.turn_end(key)
        if found == 0:
            led.end("answer", prop["answer"], prop["next"])
            break
        followup = prompts.followup(led._records()[mark:-1])
        report = run_turn("investigator", followup if ran else prompts.continued(report, followup),
                          ran)
        ran = True
    end = led.state().end
    return {"ended": end is not None, "state": end["state"] if end else None, "rounds": rounds,
            "report": report}


def agent_cmd(role: str, *, model: str, session: str, resume: bool, wrap: str,
              claude_args: str, claude: str = "claude") -> list[str]:
    """The command for one turn. The prompt goes in on stdin."""
    return [*shlex.split(wrap.replace("{role}", role)), claude, "-p", "--model", model,
            *shlex.split(claude_args), "--output-format", "stream-json", "--verbose",
            "--resume" if resume else "--session-id", session]


def read_result(stream: str) -> tuple[str, dict]:
    """The final message and the usage from a `claude -p --output-format stream-json` run."""
    res = {}
    for line in stream.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict) and ev.get("type") == "result":
            res = ev
    u = res.get("usage", {})
    usage = {"input_tokens": u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
             + u.get("cache_creation_input_tokens", 0),
             "output_tokens": u.get("output_tokens", 0), "turns": res.get("num_turns"),
             "cost_usd": res.get("total_cost_usd"), "is_error": res.get("is_error", not res)}
    return res.get("result") or "", usage


def self_cmd() -> str:
    """A shell command that runs this script, also where the file is not executable."""
    me = Path(sys.argv[0]).resolve()
    return shlex.quote(str(me)) if os.access(me, os.X_OK) else f"python3 {shlex.quote(str(me))}"


def state_dir() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "inquiry"


def key_file(ledger: Path, given: str | None = None) -> Path:
    """Where the loop keeps the key for a ledger: outside the inquiry root, so that a role that
    is held to the root cannot read it."""
    name = hashlib.sha256(str(Path(ledger).resolve()).encode()).hexdigest()[:16]
    return Path(given or os.environ.get("INQUIRY_KEY_FILE") or state_dir() / "keys" / f"{name}.key")


def loop_main(a, led: "Ledger", root: Path) -> int:
    """`inquiry loop`: start a refuter ledger and run the roles as `claude -p` turns."""
    kf = key_file(led.path, a.key_file)
    logs = Path(a.log_dir) if a.log_dir else kf.parent.parent / "loops" / kf.stem
    for d in (kf.parent, logs):
        d.mkdir(parents=True, exist_ok=True)
    read = lambda f: Path(f).read_text() if f else ""
    report = None
    if a.continue_:
        s = led.state()
        if not (s.refuter and not s.end and s.proposal and s.proposal["seq"] > s.last_status):
            raise GateError("--continue needs an open loop ledger that holds a proposed answer")
        report = read(a.report) or led.report()
    if not (a.continue_ and kf.is_file()):  # a continued loop keeps a key it already has
        kf.touch(mode=0o600)
        kf.write_text(os.urandom(32).hex())
    key = bytes.fromhex(kf.read_text())
    if not a.continue_:
        led.new(a.question, root, a.budget, refuter=True)
    tool = a.tool or self_cmd()
    prompts = Prompts(a.question, read(a.context), tool, read(a.investigator_prompt))
    models = {"investigator": a.investigator_model, "refuter": a.refuter_model}
    session, turns = str(uuid.uuid4()), []
    # The real file, not a PATH link: a sandbox given in --wrap may hide the link.
    claude = os.path.realpath(a.claude or shutil.which("claude") or "claude")
    env = {k: v for k, v in os.environ.items() if k != "INQUIRY_KEY_FILE"}
    env["INQUIRY_LEDGER"] = str(led.path.resolve())
    panes = HerdrView(logs) if a.herdr else None

    def run_turn(role: str, prompt: str, resume: bool) -> str:
        n = len(turns)
        log = logs / f"{n:02d}-{role}.jsonl"
        (logs / f"{n:02d}-{role}.prompt.md").write_text(prompt)
        cmd = agent_cmd(role, model=models[role], session=session if role == "investigator"
                        else str(uuid.uuid4()), resume=resume, wrap=a.wrap, claude_args=a.claude_args,
                        claude=claude)
        print(f"[inquiry loop] turn {n}: {role} ({models[role]})", file=sys.stderr, flush=True)
        if panes:
            panes.show(role, log)
        start = time.time()
        with log.open("w") as out, (logs / f"{n:02d}-{role}.stderr.txt").open("w") as err:
            try:
                rc = subprocess.run(cmd, input=prompt, text=True, stdout=out, stderr=err, cwd=root,
                                    env=env, timeout=a.turn_timeout).returncode
            except subprocess.TimeoutExpired:
                rc = 124
        text, usage = read_result(log.read_text())
        turns.append({"n": n, "role": role, "model": models[role], "rc": rc,
                      "wall_s": round(time.time() - start), **usage})
        (logs / "turns.json").write_text(json.dumps(turns, indent=1))
        if rc != 0 or usage["is_error"]:
            raise RuntimeError(f"the {role} turn failed (exit {rc}); see {log}")
        return text

    try:
        out = run_loop(led, key, prompts, run_turn, a.max_rounds, report)
    except RuntimeError as err:
        print(f"[inquiry loop] stopped: {err}", file=sys.stderr)
        return 1
    (logs / "loop.json").write_text(json.dumps({**out, "turns": turns}, indent=1))
    print(out["report"])
    print(f"[inquiry loop] end state: {out['state'] or 'not ended'}; refuter turns: "
          f"{out['rounds']}; turn logs: {logs}", file=sys.stderr)
    return 0 if out["ended"] else 1


def render_event(ev: dict) -> list[str]:
    """One stream-json event as lines a person can read: the text and each tool call."""
    out = []
    if ev.get("type") == "assistant":
        for c in ev.get("message", {}).get("content", []):
            if c.get("type") == "text" and c["text"].strip():
                out.append(c["text"].strip())
            elif c.get("type") == "tool_use":
                i = c.get("input", {})
                arg = i.get("command") or i.get("file_path") or i.get("pattern") or ""
                out.append(f"  $ {c.get('name')}: {str(arg)[:300]}")
    elif ev.get("type") == "result":
        out.append(f"-- turn done ({ev.get('num_turns')} steps) --")
    return out


def watch(log: Path, timeout: float = 3600, poll: float = 0.5) -> None:
    """Follow one turn's transcript until its result event."""
    end, pos = time.time() + timeout, 0
    while time.time() < end:
        if log.exists():
            with log.open() as f:
                f.seek(pos)
                chunk = f.read()
            chunk = chunk[:chunk.rfind("\n") + 1]  # whole lines only
            pos += len(chunk.encode())
            for line in chunk.splitlines():
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                print("\n".join(render_event(ev)), end="\n" if render_event(ev) else "", flush=True)
                if ev.get("type") == "result":
                    return
        time.sleep(poll)


class HerdrView:
    """Show each role's turn in a herdr pane. Display only: the roles never read a pane, and
    a herdr fault never stops the loop."""

    def __init__(self, logs: Path):
        self.logs, self.panes = logs, {}
        self.ok = os.environ.get("HERDR_ENV") == "1" and shutil.which("herdr") is not None
        if not self.ok:
            print("[inquiry loop] --herdr: not inside herdr, no panes", file=sys.stderr)

    def _herdr(self, *args: str) -> dict:
        p = subprocess.run(["herdr", *args], capture_output=True, text=True, timeout=30)
        if p.returncode != 0:
            raise OSError(p.stderr.strip()[:200])
        return json.loads(p.stdout) if p.stdout.strip().startswith("{") else {}

    def show(self, role: str, log: Path) -> None:
        if not self.ok:
            return
        try:
            if role not in self.panes:
                direction = "down" if self.panes else "right"
                target = ["--pane", next(iter(self.panes.values()))] if self.panes else ["--current"]
                res = self._herdr("pane", "split", *target, "--direction", direction,
                                  "--cwd", str(self.logs), "--no-focus")
                self.panes[role] = res["result"]["pane"]["pane_id"]
            self._herdr("pane", "run", self.panes[role], f"clear; echo '== {role}: {log.name} =="
                        f"'; {self_cmd()} watch {shlex.quote(str(log))}")
        except (OSError, KeyError, ValueError, subprocess.TimeoutExpired) as err:
            self.ok = False
            print(f"[inquiry loop] --herdr: no panes ({err})", file=sys.stderr)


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
    v.add_argument("--key-file", help="the loop's key, to check the turn records of a loop ledger")
    lp = sub.add_parser("loop", help="run an investigator and a refuter as `claude -p` turns",
                        description="Start an inquiry and run two roles in turn. They share only "
                        "the ledger. `end answer` is held until a refuter turn finds nothing.")
    lp.add_argument("question")
    lp.add_argument("--investigator-model", default="sonnet")
    lp.add_argument("--refuter-model", default="opus",
                    help="a different model from the investigator's does not share its blind spots")
    lp.add_argument("--max-rounds", type=int, default=2, help="most refuter turns (default 2)")
    lp.add_argument("--budget", type=int, default=0, help="most moves (0 = no limit)")
    lp.add_argument("--root", help="the folder that holds the evidence (default: the git root)")
    lp.add_argument("--context", metavar="FILE", help="the setting, given to both roles")
    lp.add_argument("--investigator-prompt", metavar="FILE",
                    help="use this text as the whole investigator prompt")
    lp.add_argument("--tool", help="how the roles call this tool (default: this script's path)")
    lp.add_argument("--wrap", default="", metavar="CMD",
                    help="a command put before `claude`, such as a sandbox; {role} is replaced")
    lp.add_argument("--claude", metavar="PATH", help="the claude program (default: from PATH)")
    lp.add_argument("--claude-args", default="--allowedTools Bash,Read,Grep,Glob",
                    help="more arguments for each `claude -p` run")
    lp.add_argument("--log-dir", help="where the turn transcripts go (keep it outside the root)")
    lp.add_argument("--key-file", help="where to write the loop's key (keep it outside the root)")
    lp.add_argument("--turn-timeout", type=float, default=1800)
    lp.add_argument("--continue", dest="continue_", action="store_true",
                    help="go on from a loop ledger that holds a proposed answer: start at the "
                    "refuter, and give a later investigator turn a fresh session")
    lp.add_argument("--report", metavar="FILE",
                    help="with --continue: the report that came with the proposal")
    lp.add_argument("--herdr", action="store_true", help="show each role's turn in a herdr pane")
    w = sub.add_parser("watch", help="follow one loop turn's transcript in plain lines")
    w.add_argument("log")
    a = p.parse_args(argv)

    root = Path(a.root).resolve() if getattr(a, "root", None) else find_root(Path.cwd())
    path = Path(a.ledger or os.environ.get("INQUIRY_LEDGER") or root / ".inquiry" / "ledger.jsonl")
    led = Ledger(path)
    try:
        if a.cmd == "watch":
            watch(Path(a.log))
        elif a.cmd == "loop":
            return loop_main(a, led, root)
        elif a.cmd == "new":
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
            kf = key_file(path, a.key_file)
            probs = led.verify(set(a.rerun) if a.rerun is not None else None,
                               bytes.fromhex(kf.read_text()) if kf.is_file() else None)
            print("\n".join(probs) or "ok")
            return 1 if probs else 0
    except Held as err:
        print(f"held: {err}", file=sys.stderr)
        return 3
    except GateError as err:
        print(f"refused: {err}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
