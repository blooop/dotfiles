"""Tests for the agent-tell matching function, on fake `herdr agent list` rows. Run:
    python3 -m unittest discover -s <scripts dir>/tests
"""
import importlib.machinery, importlib.util, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
SRC = next(p for p in (HERE / "agent-tell", HERE / "executable_agent-tell") if p.exists())
loader = importlib.machinery.SourceFileLoader("agent_tell", str(SRC))
spec = importlib.util.spec_from_loader("agent_tell", loader)
at = importlib.util.module_from_spec(spec); loader.exec_module(at)


def row(pane, title, sid=None, cwd="/home/u", agent="claude", name=None):
    r = {"agent": agent, "pane_id": pane, "terminal_title_stripped": title, "cwd": cwd, "agent_status": "idle"}
    if sid:
        r["agent_session"] = {"value": sid}
    if name:
        r["name"] = name
    return r


ROWS = [
    row("p1", "Land PR 1234", "aaaaaaaa-1"),
    row("p2", "repo@feature/fast-build"),
    row("p3", "Unrelated work", "bbbbbbbb-2"),
    row("p4", "Review 12345", "cccccccc-3"),
    row("me", "Coordinator on 1234", "dddddddd-4"),
    {"pane_id": "p5", "terminal_title_stripped": "plain shell 1234"},  # not an agent
]


def panes(found):
    return [r["pane_id"] for r, _ in found]


class MatchAgents(unittest.TestCase):
    def test_number_matches_whole_number_only(self):
        self.assertEqual(panes(at.match_agents(ROWS, "1234", self_pane="me")), ["p1"])

    def test_url_reduces_to_number(self):
        found = at.match_agents(ROWS, "https://github.com/o/r/pull/1234", self_pane="me")
        self.assertEqual(panes(found), ["p1"])

    def test_branch_matches_repo_at_branch(self):
        found = at.match_agents(ROWS, "feature/fast-build", self_pane="me")
        self.assertEqual(found[0][1], "repo@branch")
        self.assertEqual(panes(found), ["p2"])

    def test_session_find_prefix(self):
        found = at.match_agents(ROWS, "some text", ["bbbbbbbb"], self_pane="me")
        self.assertEqual(panes(found), ["p3"])
        self.assertIn("session_find", found[0][1])

    def test_never_self_never_non_agent(self):
        found = at.match_agents(ROWS, "1234", ["dddddddd"], self_pane="me")
        self.assertNotIn("me", panes(found))
        self.assertNotIn("p5", panes(found))

    def test_all_skips_self(self):
        found = at.match_agents(ROWS, "x", self_pane="me", everyone=True)
        self.assertEqual(panes(found), ["p1", "p2", "p3", "p4"])

    def test_no_match(self):
        self.assertEqual(at.match_agents(ROWS, "nothing here", self_pane="me"), [])


if __name__ == "__main__":
    unittest.main()
