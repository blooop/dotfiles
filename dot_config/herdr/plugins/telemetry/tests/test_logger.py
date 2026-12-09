"""Tests for logger.py's pure helpers; no herdr server needed. Run:
    python3 -m unittest discover -s <plugin dir>/tests
"""
import importlib.util, json, os, socket, tempfile, threading, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
SRC = next(p for p in (HERE / "logger.py", HERE / "executable_logger.py") if p.exists())
spec = importlib.util.spec_from_file_location("telemetry_logger", SRC)
lg = importlib.util.module_from_spec(spec); spec.loader.exec_module(lg)


def not_found(pid):
    return {"id": "telemetry-status", "error": {"code": "pane_not_found", "message": f"pane {pid} not found"}}


class FakeHerdr:
    """A `sub` that refuses any list holding a closed pane, naming the first one."""

    def __init__(self, closed=(), other=None):
        self.closed, self.other, self.calls = set(closed), other, []

    def __call__(self, ids):
        self.calls.append(list(ids))
        if self.other:
            raise lg.AckError("status", self.other)
        gone = [i for i in ids if i in self.closed]
        if gone:
            raise lg.AckError("status", not_found(gone[0]))
        return ("conn", tuple(ids))


class SubscribeStatus(unittest.TestCase):
    def test_all_open(self):
        sub = FakeHerdr()
        self.assertEqual(lg.subscribe_status(["a", "b"], sub), (("conn", ("a", "b")), ["a", "b"]))
        self.assertEqual(len(sub.calls), 1)

    def test_drops_each_missing_pane_and_retries(self):
        sub = FakeHerdr(closed={"w3:p1MV", "c"})
        conn, ids = lg.subscribe_status(["a", "w3:p1MV", "b", "c"], sub)
        self.assertEqual(ids, ["a", "b"])
        self.assertEqual(conn, ("conn", ("a", "b")))
        self.assertEqual(len(sub.calls), 3)

    def test_every_pane_gone_gives_no_stream(self):
        self.assertEqual(lg.subscribe_status(["a"], FakeHerdr(closed={"a"})), (None, []))
        self.assertEqual(lg.subscribe_status([], FakeHerdr()), (None, []))

    def test_other_refusal_raises(self):
        other = {"error": {"code": "internal", "message": "boom"}}
        with self.assertRaises(lg.AckError):
            lg.subscribe_status(["a"], FakeHerdr(other=other))

    def test_refusal_for_a_pane_not_on_the_list_raises(self):
        def sub(ids):
            raise lg.AckError("status", not_found("zz"))
        with self.assertRaises(lg.AckError):
            lg.subscribe_status(["a"], sub)

    def test_tries_are_bounded(self):
        sub = FakeHerdr(closed=set("abcde"))
        with self.assertRaises(ConnectionError):
            lg.subscribe_status(list("abcdef"), sub, tries=3)
        self.assertEqual(len(sub.calls), 3)

    def test_error_text_keeps_the_ack(self):
        e = lg.AckError("status", not_found("w3:p1MV"))
        self.assertEqual(f"{type(e).__name__}: {e}"[:300].split(":")[0], "AckError")
        self.assertTrue(str(e).startswith("status: {'id': 'telemetry-status', 'error': {'code': 'pane_not_found'"))
        self.assertIsInstance(e, ConnectionError)


class MissingPane(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(lg.missing_pane(not_found("w3:p1MV")), "w3:p1MV")
        self.assertIsNone(lg.missing_pane({"error": {"code": "other", "message": "pane x not found"}}))
        self.assertIsNone(lg.missing_pane({"result": {"type": "subscription_started"}}))
        self.assertIsNone(lg.missing_pane(None))


class ErrorLogRule(unittest.TestCase):
    def test_once_then_hourly_and_on_change(self):
        e = lg.ErrorLog(repeat_s=3600)
        self.assertTrue(e.should_log("x", 0))
        self.assertFalse(e.should_log("x", 5))
        self.assertFalse(e.should_log("x", 3599))
        self.assertTrue(e.should_log("x", 3600))  # still failing an hour later: log again
        self.assertTrue(e.should_log("y", 3601))  # a new error logs at once
        e.clear()
        self.assertTrue(e.should_log("y", 3602))  # after a good connect the same error is news


class RunAgainstFakeServer(unittest.TestCase):
    """run() on a fake herdr socket: a pane that closed before the status subscribe
    is dropped, the global stream stays up, and no logger_error is written."""

    def test_missing_pane_does_not_end_run(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        sock_path, status_calls = os.path.join(tmp.name, "herdr.sock"), []
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); srv.bind(sock_path); srv.listen(8)
        self.addCleanup(srv.close)
        conns = []

        def serve():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                conns.append(c)
                req = json.loads(c.makefile("rb").readline())
                ids = [s.get("pane_id") for s in req["params"]["subscriptions"] if s.get("pane_id")]
                ok = {"id": req["id"], "result": {"type": "subscription_started"}}
                if req["id"] == "telemetry-status":
                    status_calls.append(ids)
                    if "b" in ids:
                        c.sendall((json.dumps(not_found("b")) + "\n").encode()); c.close(); continue
                    c.sendall((json.dumps(ok) + "\n").encode())
                    c.sendall((json.dumps({"event": "pane.agent_status_changed",
                                           "data": {"pane_id": "a", "agent_status": "done"}}) + "\n").encode())
                    conns[0].close()  # end the global stream: run() returns by raising
                else:
                    c.sendall((json.dumps(ok) + "\n").encode())

        threading.Thread(target=serve, daemon=True).start()
        saved = {k: getattr(lg, k) for k in ("SOCK", "OUT", "panes", "herdr_version", "protocol")}
        self.addCleanup(lambda: [setattr(lg, k, v) for k, v in saved.items()])
        lg.SOCK, lg.OUT = sock_path, tmp.name
        lg.panes = lambda: [{"pane_id": "a", "agent_status": "working"}, {"pane_id": "b"}]
        lg.herdr_version = lg.protocol = lambda: None
        with self.assertRaisesRegex(ConnectionError, "global stream closed"):
            lg.run()
        self.assertEqual(status_calls, [["a", "b"], ["a"]])
        evs = [json.loads(l)["ev"] for f in os.listdir(tmp.name) if f.endswith(".jsonl")
               for l in open(os.path.join(tmp.name, f))]
        self.assertIn("logger_connected", evs)
        self.assertIn("panes", evs)
        self.assertNotIn("logger_error", evs)


if __name__ == "__main__":
    unittest.main()
