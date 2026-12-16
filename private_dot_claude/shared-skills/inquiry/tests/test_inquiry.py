"""Tests for the inquiry ledger and its gate. Run:
    python3 -m unittest discover -s <inquiry skill dir>/tests
"""
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "scripts"
SRC = next(p for p in (HERE / "inquiry.py", HERE / "executable_inquiry.py") if p.exists())
loader = importlib.machinery.SourceFileLoader("inquiry", str(SRC))
spec = importlib.util.spec_from_loader("inquiry", loader)
inq = importlib.util.module_from_spec(spec)
sys.modules["inquiry"] = inq  # dataclasses look the module up by name
loader.exec_module(inq)


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "job.log").write_text("start\nerror: No route to host\nend\n")
        self.led = inq.Ledger(self.root / ".inquiry" / "ledger.jsonl")
        self.led.new("why did the job fail", self.root, budget=3)

    def tearDown(self):
        self.tmp.cleanup()

    def grep(self, cid, pattern, mode="support"):
        return self.led.check(cid, "grep", {"file": "job.log", "pattern": pattern, "mode": mode})

    def test_new_claim_is_open_and_listed_as_not_known(self):
        cid = self.led.claim("the host was unreachable")
        self.assertEqual(self.led.state().claims[cid].status, "open")
        self.assertIn("Not known (open)\n- C1", self.led.report())

    def test_evidence_pointer_changes_no_status(self):
        cid = self.led.claim("x")
        self.led.evidence(cid, "log", "job.log:2")
        self.assertEqual(self.led.state().claims[cid].status, "open")

    def test_grep_hit_supports_with_a_citation(self):
        cid = self.led.claim("unreachable")
        r = self.grep(cid, "No route to host")
        self.assertEqual(r["verdict"], "supported")
        self.assertIn("job.log:2", r["detail"])
        self.assertEqual(self.led.state().claims[cid].status, "supported")

    def test_grep_miss_is_inconclusive(self):
        cid = self.led.claim("disk full")
        self.assertEqual(self.grep(cid, "No space left")["verdict"], "inconclusive")
        self.assertEqual(self.led.state().claims[cid].status, "open")

    def test_grep_refute_mode(self):
        cid = self.led.claim("the job never started")
        self.grep(cid, "^start$", mode="refute")
        self.assertEqual(self.led.state().claims[cid].status, "refuted")

    def test_refutation_reopens_dependants(self):
        a = self.led.claim("premise")
        b = self.led.claim("conclusion", depends_on=[a])
        self.grep(a, "No route")
        self.grep(b, "No route")
        self.assertEqual(self.led.state().claims[b].status, "supported")
        self.grep(a, "end", mode="refute")
        s = self.led.state()
        self.assertEqual(s.claims[a].status, "refuted")
        self.assertEqual(s.claims[b].status, "open")
        self.assertIn("premise C1 refuted", s.claims[b].because)

    def test_answer_needs_supported_claim_and_premises(self):
        a = self.led.claim("premise")
        b = self.led.claim("cause", depends_on=[a])
        self.grep(b, "No route")
        with self.assertRaisesRegex(inq.GateError, "C1 is open"):
            self.led.end("answer", b, "fix it")
        self.grep(a, "No route")
        self.led.end("answer", b, "fix it")
        self.assertIn("End state: **answer**", self.led.report())

    def test_limits_and_abstain_need_a_next_move(self):
        with self.assertRaisesRegex(inq.GateError, "next best move"):
            self.led.end("limits", None, " ")
        self.led.end("abstain", None, "ask the owner")

    def test_budget_is_enforced(self):
        for i in range(3):
            self.led.move(f"m{i}")
        with self.assertRaisesRegex(inq.GateError, "budget"):
            self.led.move("one more")

    def test_unknown_checker_is_refused(self):
        cid = self.led.claim("x")
        with self.assertRaisesRegex(inq.GateError, "unknown checker"):
            self.led.check(cid, "trust_me", {})
        self.assertEqual(self.led.state().checks, [])

    def test_no_operation_after_end(self):
        self.led.end("abstain", None, "next")
        with self.assertRaisesRegex(inq.GateError, "ended"):
            self.led.claim("late")

    def test_new_refuses_open_inquiry_and_archives_ended_one(self):
        with self.assertRaisesRegex(inq.GateError, "open"):
            self.led.new("again", self.root, 0)
        self.led.end("abstain", None, "next")
        archived = self.led.new("again", self.root, 0)
        self.assertTrue(archived.exists())
        self.assertEqual(self.led.state().question, "again")

    def test_verify_ok_then_catches_a_hand_written_status(self):
        cid = self.led.claim("x")
        self.grep(cid, "No route")
        self.assertEqual(self.led.verify(), [])
        y = self.led.claim("y")
        with self.led.path.open("a") as f:
            seq = len(self.led._records())
            f.write(json.dumps({"seq": seq, "ts": 0, "t": "status", "claim": y,
                                "status": "supported", "because": "I read it"}) + "\n")
        self.assertTrue(any("no check record" in p for p in self.led.verify()))

    def test_verify_catches_changed_evidence_and_a_removed_record(self):
        cid = self.led.claim("x")
        self.grep(cid, "No route")
        (self.root / "job.log").write_text("all fine\n")
        self.assertTrue(any("now says inconclusive" in p for p in self.led.verify()))
        lines = self.led.path.read_text().splitlines()
        self.led.path.write_text("\n".join(lines[:1] + lines[2:]) + "\n")
        self.assertTrue(any("gap" in p for p in self.led.verify()))


class CmdCheckerTest(unittest.TestCase):
    def run_cmd(self, **args):
        return inq.check_cmd(args, Path(tempfile.gettempdir()))

    def test_expect_pass_and_fail(self):
        self.assertEqual(self.run_cmd(run="true")["verdict"], "supported")
        self.assertEqual(self.run_cmd(run="false")["verdict"], "refuted")
        self.assertEqual(self.run_cmd(run="false", expect="fail")["verdict"], "supported")

    def test_pattern_must_match_for_a_pass(self):
        self.assertEqual(self.run_cmd(run="echo hello", pattern="hello")["verdict"], "supported")
        self.assertEqual(self.run_cmd(run="echo hello", pattern="bye")["verdict"], "refuted")

    def test_mixed_runs_are_inconclusive_unless_mixed_is_the_claim(self):
        with tempfile.TemporaryDirectory() as d:
            flip = f"test -e {d}/x && rm {d}/x || {{ touch {d}/x; false; }}"
            r = self.run_cmd(run=flip, runs=4)
            self.assertEqual(r["verdict"], "inconclusive")
            self.assertIn("2 pass, 2 fail of 4", r["detail"])
            self.assertEqual(self.run_cmd(run=flip, runs=2, expect="mixed")["verdict"], "supported")
            self.assertEqual(self.run_cmd(run="true", runs=3, expect="mixed")["verdict"], "inconclusive")

    def test_timeout_counts_as_a_fail(self):
        r = self.run_cmd(run="sleep 5", timeout=0.2, expect="fail")
        self.assertEqual(r["verdict"], "supported")
        self.assertIn("timed out", r["detail"])


class CliTest(unittest.TestCase):
    def test_cli_round_trip_in_a_git_repo(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True)
            Path(d, "app.log").write_text("Traceback\nKeyError: 'port'\n")
            old = os.getcwd()
            os.chdir(d)
            env = os.environ.pop("INQUIRY_LEDGER", None)
            try:
                def cli(*argv):
                    out, err = io.StringIO(), io.StringIO()
                    with redirect_stdout(out), redirect_stderr(err):
                        try:
                            rc = inq.main(list(argv))
                        except SystemExit as e:  # argparse rejects a bad argument
                            rc = e.code
                    return rc, out.getvalue() + err.getvalue()

                self.assertEqual(cli("new", "why did the app crash")[0], 0)
                self.assertEqual(cli("claim", "a config key is missing")[1].strip(), "C1")
                rc, out = cli("check", "C1", "grep", "--file", "app.log", "--pattern", "KeyError")
                self.assertEqual(rc, 0)
                self.assertTrue(out.startswith("supported: app.log:2"))
                rc, out = cli("check", "C1", "nope")
                self.assertNotEqual(rc, 0)
                self.assertEqual(cli("end", "answer", "--answer", "C1", "--next", "add the key")[0], 0)
                self.assertEqual(cli("verify")[1].strip(), "ok")
                self.assertIn(".inquiry/", Path(d, ".git/info/exclude").read_text())
                status = subprocess.run(["git", "status", "--porcelain"], capture_output=True,
                                        text=True).stdout
                self.assertNotIn(".inquiry", status)
            finally:
                os.chdir(old)
                if env is not None:
                    os.environ["INQUIRY_LEDGER"] = env


KEY = b"k" * 32


class RefuterGateTest(unittest.TestCase):
    """A ledger started with refuter=True holds `end answer` until a refuter turn finds nothing."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "job.log").write_text("start\nwarn: retry 1\nerror: No route to host\nend\n")
        self.led = inq.Ledger(self.root / ".inquiry" / "ledger.jsonl")
        self.led.new("why did the job fail", self.root, budget=0, refuter=True)
        self.cid = self.led.claim("the host was unreachable")
        self.grep(self.cid, "No route")

    def tearDown(self):
        self.tmp.cleanup()

    def grep(self, cid, pattern, mode="support"):
        return self.led.check(cid, "grep", {"file": "job.log", "pattern": pattern, "mode": mode})

    def refuter_turn(self, work=lambda: None):
        self.led.turn_start("refuter", KEY)
        work()
        return self.led.turn_end(KEY)

    def test_supported_answer_is_held_and_recorded_as_a_proposal(self):
        with self.assertRaisesRegex(inq.Held, "refuter"):
            self.led.end("answer", self.cid, "power-cycle the host")
        s = self.led.state()
        self.assertIsNone(s.end)
        self.assertEqual((s.proposal["answer"], s.proposal["next"]), (self.cid, "power-cycle the host"))

    def test_unsupported_answer_is_refused_not_held(self):
        other = self.led.claim("disk full")
        with self.assertRaises(inq.GateError) as cm:
            self.led.end("answer", other, "x")
        self.assertNotIsInstance(cm.exception, inq.Held)
        self.assertIsNone(self.led.state().proposal)

    def test_clean_refuter_turn_opens_the_gate(self):
        self.assertEqual(self.refuter_turn(), 0)
        self.led.end("answer", self.cid, "power-cycle the host")
        self.assertEqual(self.led.state().end["state"], "answer")
        self.assertEqual(self.led.verify(key=KEY), [])

    def test_a_refuter_turn_that_adds_a_claim_is_not_a_pass(self):
        found = self.refuter_turn(lambda: self.led.claim("the retry is the real fault"))
        self.assertEqual(found, 1)
        with self.assertRaises(inq.Held):
            self.led.end("answer", self.cid, "x")

    def test_a_status_change_after_the_pass_closes_the_gate_again(self):
        self.refuter_turn()
        other = self.led.claim("a retry happened")
        self.grep(other, "retry")
        with self.assertRaises(inq.Held):
            self.led.end("answer", self.cid, "x")
        self.refuter_turn()
        self.led.end("answer", self.cid, "x")

    def test_refuter_checks_set_statuses_and_count_as_found(self):
        found = self.refuter_turn(lambda: self.grep(self.cid, "^end$", mode="refute"))
        self.assertEqual(found, 1)
        self.assertEqual(self.led.state().claims[self.cid].status, "refuted")

    def test_a_refuter_check_that_confirms_a_supported_claim_finds_nothing(self):
        self.assertEqual(self.refuter_turn(lambda: self.grep(self.cid, "No route to")), 0)
        self.led.end("answer", self.cid, "x")
        self.assertEqual(self.led.verify(key=KEY), [])

    def test_refuter_cannot_end_and_its_records_are_marked(self):
        self.led.turn_start("refuter", KEY)
        rival = self.led.claim("rival")
        with self.assertRaisesRegex(inq.GateError, "refuter cannot end"):
            self.led.end("abstain", None, "x")
        self.led.turn_end(KEY)
        rec = next(r for r in self.led._records() if r.get("id") == rival)
        self.assertEqual(rec["by"], "refuter")
        self.assertIn("(added by the refuter)", self.led.report())

    def test_limits_and_abstain_need_no_refuter(self):
        self.led.end("limits", None, "look at the host")

    def test_verify_needs_the_key_for_turn_records(self):
        self.refuter_turn()
        self.assertTrue(any("key" in p for p in self.led.verify()))
        self.assertEqual(self.led.verify(key=KEY), [])
        self.assertTrue(any("turn#" in p for p in self.led.verify(key=b"wrong")))

    def test_verify_catches_a_forged_refuter_pass(self):
        n = len(self.led._records())
        with self.led.path.open("a") as f:
            for i, ev in enumerate(("start", "end")):
                f.write(json.dumps({"seq": n + i, "ts": 0, "t": "turn", "event": ev,
                                    "role": "refuter", "found": 0, "mac": "0" * 64}) + "\n")
        self.led.end("answer", self.cid, "x")  # the gate reads the forged pass...
        probs = self.led.verify(key=KEY)       # ...and verify catches it
        self.assertTrue(any("turn#" in p and "forged" in p for p in probs), probs)

    def test_verify_catches_a_hand_written_answer_with_no_pass(self):
        n = len(self.led._records())
        with self.led.path.open("a") as f:
            f.write(json.dumps({"seq": n, "ts": 0, "t": "end", "state": "answer",
                                "answer": self.cid, "next": "x"}) + "\n")
        self.assertTrue(any("no clean refuter turn" in p for p in self.led.verify(key=KEY)))

    def test_verify_catches_an_edit_before_a_real_pass(self):
        self.refuter_turn()
        lines = self.led.path.read_text().splitlines()
        lines[1] = lines[1].replace("unreachable", "reachable")
        self.led.path.write_text("\n".join(lines) + "\n")
        self.assertTrue(any("turn#" in p for p in self.led.verify(key=KEY)))

    def test_cli_exit_code_for_a_held_answer(self):
        err = io.StringIO()
        with redirect_stderr(err):
            rc = inq.main(["--ledger", str(self.led.path), "end", "answer", "--answer", self.cid,
                           "--next", "x"])
        self.assertEqual(rc, 3)
        self.assertTrue(err.getvalue().startswith("held:"))


class LoopTest(unittest.TestCase):
    """run_loop with scripted roles in place of `claude -p`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "job.log").write_text("warn: retry 1\nretry ok\nerror: No route to host\n")
        self.led = inq.Ledger(self.root / ".inquiry" / "ledger.jsonl")
        self.led.new("why did the job fail", self.root, budget=0, refuter=True)
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def grep(self, cid, pattern, mode="support"):
        return self.led.check(cid, "grep", {"file": "job.log", "pattern": pattern, "mode": mode})

    def propose(self, cid):
        try:
            self.led.end("answer", cid, "next")
        except inq.GateError:
            pass

    def loop(self, script, **kw):
        """script: {role: [callable, ...]}; each callable acts on the ledger and returns a message."""
        def run_turn(role, prompt, resume):
            self.calls.append((role, resume, prompt))
            return script[role].pop(0)()
        return inq.run_loop(self.led, KEY, inq.Prompts("Q", "", "inquiry"), run_turn, **kw)

    def first_answer(self):
        cid = self.led.claim("the host was unreachable")
        self.grep(cid, "No route")
        self.propose(cid)
        return "report 1"

    def test_clean_pass_ends_with_the_proposed_answer(self):
        out = self.loop({"investigator": [self.first_answer], "refuter": [lambda: "nothing"]})
        self.assertEqual(self.led.state().end["state"], "answer")
        self.assertEqual((out["report"], out["rounds"], out["ended"]), ("report 1", 1, True))
        self.assertEqual([(r, res) for r, res, _ in self.calls],
                         [("investigator", False), ("refuter", False)])
        self.assertEqual(self.led.verify(key=KEY), [])

    def test_refuter_prompt_has_the_ledger_but_not_the_investigators_message(self):
        self.loop({"investigator": [self.first_answer], "refuter": [lambda: "nothing"]})
        prompt = self.calls[1][2]
        self.assertIn("the host was unreachable", prompt)
        self.assertNotIn("report 1", prompt)

    def test_a_finding_goes_back_to_the_investigator(self):
        def refute():
            self.grep("C1", "retry ok", mode="refute")
            return "found"

        def give_up():
            self.led.end("limits", None, "look at the host")
            return "report 2"

        out = self.loop({"investigator": [self.first_answer, give_up], "refuter": [refute]})
        self.assertEqual(self.led.state().end["state"], "limits")
        self.assertEqual(out["report"], "report 2")
        role, resume, prompt = self.calls[2]
        self.assertEqual((role, resume), ("investigator", True))
        self.assertIn("C1", prompt)
        self.assertIn("refuted", prompt)

    def test_rounds_run_out_and_the_investigator_must_end_without_an_answer(self):
        def rival():
            self.led.claim("another rival")
            return "found"

        def again():
            self.propose("C1")
            return "report again"

        def last():
            self.led.end("abstain", None, "ask")
            return "final"

        out = self.loop({"investigator": [self.first_answer, again, last], "refuter": [rival, rival]},
                        max_rounds=2)
        self.assertEqual((out["rounds"], out["report"]), (2, "final"))
        self.assertEqual(self.led.state().end["state"], "abstain")
        self.assertIn("limits", self.calls[-1][2])

    def test_limits_at_once_needs_no_refuter(self):
        def limits():
            self.led.end("limits", None, "look")
            return "r"

        out = self.loop({"investigator": [limits], "refuter": []})
        self.assertEqual((out["rounds"], out["ended"]), (0, True))

    def test_an_investigator_that_does_not_end_is_asked_once_more(self):
        out = self.loop({"investigator": [lambda: "thinking", lambda: "still"], "refuter": []})
        self.assertFalse(out["ended"])
        self.assertEqual(len(self.calls), 2)

    def test_a_crashed_refuter_turn_is_closed_and_is_no_pass(self):
        def crash():
            raise RuntimeError("the model call failed")

        with self.assertRaises(RuntimeError):
            self.loop({"investigator": [self.first_answer], "refuter": [crash]})
        s = self.led.state()
        self.assertIsNone(s.turn)
        self.assertIsNone(s.end)
        with self.assertRaises(inq.Held):
            self.led.end("answer", "C1", "x")

    def test_continue_starts_at_the_refuter_and_a_pass_ends_with_the_proposal(self):
        self.first_answer()
        self.assertEqual(self.led.verify(key=KEY), [])  # a proposal with no turn records yet
        out = self.loop({"investigator": [], "refuter": [lambda: "nothing"]}, report="report 0")
        self.assertEqual([(r, res) for r, res, _ in self.calls], [("refuter", False)])
        self.assertEqual((self.led.state().end["state"], out["report"]), ("answer", "report 0"))
        self.assertEqual(self.led.verify(key=KEY), [])

    def test_continue_sends_a_finding_to_a_fresh_investigator_with_the_report(self):
        self.first_answer()

        def refute():
            self.grep("C1", "retry ok", mode="refute")
            return "found"

        def again():
            self.led.claim("another rival")
            return "found"

        def repropose():
            self.grep("C1", "No route")
            self.propose("C1")
            return "report 1"

        def last():
            self.led.end("limits", None, "look at the host")
            return "final"

        out = self.loop({"investigator": [repropose, last], "refuter": [refute, again]},
                        report="report 0", max_rounds=2)
        self.assertEqual([(r, res) for r, res, _ in self.calls],
                         [("refuter", False), ("investigator", False), ("refuter", False),
                          ("investigator", True)])
        prompt = self.calls[1][2]
        for text in ("Q", "report 0", "A refuter took a turn", "refuted", "inquiry status"):
            self.assertIn(text, prompt)
        self.assertEqual((out["report"], self.led.state().end["state"]), ("final", "limits"))
        self.assertIn("A refuter took a turn", self.calls[3][2])
        self.assertNotIn("report 0", self.calls[3][2])  # resumed: the session has the report
        self.assertEqual(self.led.verify(key=KEY), [])


class ContinueCliTest(unittest.TestCase):
    """`inquiry loop --continue` on a ledger that already holds a proposal."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name, "work")
        self.root.mkdir()
        (self.root / "job.log").write_text("error: No route to host\n")
        self.led = inq.Ledger(self.root / "ledger.jsonl")
        self.led.new("why did the job fail", self.root, budget=0, refuter=True)
        self.claude = Path(self.tmp.name, "claude")
        self.claude.write_text("#!/bin/sh\ncat > /dev/null\n"
                               "echo '{\"type\": \"result\", \"result\": \"REFUTER: nothing found\"}'\n")
        self.claude.chmod(0o755)
        self.key = Path(self.tmp.name, "key")

    def tearDown(self):
        self.tmp.cleanup()

    def run_loop(self):
        logs = Path(self.tmp.name, "logs")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rc = inq.main(["--ledger", str(self.led.path), "loop", "why did the job fail",
                           "--continue", "--root", str(self.root), "--claude", str(self.claude),
                           "--key-file", str(self.key), "--log-dir", str(logs)])
        return rc, sorted(p.name for p in logs.glob("*.prompt.md")) if logs.exists() else []

    def test_continue_runs_the_refuter_on_the_held_answer(self):
        cid = self.led.claim("the host was unreachable")
        self.led.check(cid, "grep", {"file": "job.log", "pattern": "No route", "mode": "support"})
        with self.assertRaises(inq.Held):
            self.led.end("answer", cid, "power-cycle the host")
        rc, prompts = self.run_loop()
        self.assertEqual((rc, prompts), (0, ["00-refuter.prompt.md"]))
        self.assertEqual(self.led.state().end["state"], "answer")
        self.assertEqual(self.led.verify(key=bytes.fromhex(self.key.read_text())), [])

    def test_continue_without_a_proposal_is_refused(self):
        self.led.claim("the host was unreachable")
        before = self.led.path.read_text()
        rc, prompts = self.run_loop()
        self.assertEqual((rc, prompts), (2, []))
        self.assertEqual(self.led.path.read_text(), before)


class AgentCommandTest(unittest.TestCase):
    def test_command_line_for_each_role(self):
        cmd = inq.agent_cmd("refuter", model="opus", session="S", resume=False,
                            wrap="box --cfg cfg-{role} --", claude_args="--tools Bash,Read")
        self.assertEqual(cmd[:4], ["box", "--cfg", "cfg-refuter", "--"])
        self.assertIn("opus", cmd)
        self.assertEqual(cmd[cmd.index("--session-id") + 1], "S")
        self.assertIn("--tools", cmd)
        again = inq.agent_cmd("investigator", model="sonnet", session="S", resume=True, wrap="",
                              claude_args="")
        self.assertEqual(again[again.index("--resume") + 1], "S")
        self.assertNotIn("--session-id", again)

    def test_result_is_read_from_the_stream(self):
        stream = "\n".join([json.dumps({"type": "system"}), "not json", json.dumps(
            {"type": "result", "result": "the report", "num_turns": 4, "total_cost_usd": 0.5,
             "usage": {"input_tokens": 10, "cache_read_input_tokens": 100,
                       "cache_creation_input_tokens": 20, "output_tokens": 7}})])
        text, usage = inq.read_result(stream)
        self.assertEqual(text, "the report")
        self.assertEqual((usage["input_tokens"], usage["output_tokens"], usage["turns"]), (130, 7, 4))


    def test_watch_prints_text_and_tool_calls_until_the_result(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d, "00-refuter.jsonl")
            log.write_text("\n".join(json.dumps(e) for e in [
                {"type": "assistant", "message": {"content": [
                    {"type": "text", "text": "I read the log."},
                    {"type": "tool_use", "name": "Bash", "input": {"command": "grep -n err a.log"}}]}},
                {"type": "user", "message": {"content": []}},
                {"type": "result", "num_turns": 2}]) + "\n")
            out = io.StringIO()
            with redirect_stdout(out):
                inq.watch(log, timeout=5, poll=0.01)
        self.assertEqual(out.getvalue().splitlines(),
                         ["I read the log.", "  $ Bash: grep -n err a.log", "-- turn done (2 steps) --"])


if __name__ == "__main__":
    unittest.main()
