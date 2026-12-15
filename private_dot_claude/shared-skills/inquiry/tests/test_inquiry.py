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


if __name__ == "__main__":
    unittest.main()
