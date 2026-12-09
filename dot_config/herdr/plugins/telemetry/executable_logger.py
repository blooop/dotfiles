#!/usr/bin/env python3
"""Log herdr focus and agent-status events to a daily JSONL file.

The usage-review skill reads this for the timing metrics the Claude
transcripts cannot give: how long an agent sits blocked or idle before you
look at it, how many agents work at once, how often focus moves.

Two socket connections, because herdr resets a connection that sends a second
`events.subscribe` after the first one started:

  - `global`: focus, pane lifecycle and agent detection. Stays up.
  - `status`: `pane.agent_status_changed`, which herdr only offers per pane.
    Rebuilt with the current pane list whenever a pane appears, closes or
    becomes an agent, and at least once an hour. The new one opens before the
    old one closes, so no change is missed; the duplicates that overlap causes
    are dropped by only logging a status that differs from the last one seen
    for that pane.

A pane can close between the pane list and the subscribe, and herdr then
refuses the whole subscribe with `pane_not_found`. The logger drops the pane
it names and subscribes again with the rest. When the status stream still
cannot be built, the old one (if any) and the global stream stay up, and the
rebuild is tried again a minute later.

Each (re)build also logs a `panes` snapshot, which carries the pane -> Claude
session_id mapping (`agent_session.value`) that joins this log to
~/.claude/telemetry/claude-*.jsonl.

Started by the plugin's [[startup]] hook on every server start and handoff; a
flock keeps it to one logger. It never writes to herdr, only subscribes and
lists. While the server socket accepts a connection it keeps retrying; it
exits after ten minutes in which the socket refuses every connection, and
the next server start brings it back. An error that repeats is logged once,
and again every hour while it holds, so a silent log means a quiet server,
not a stuck logger.
"""

import fcntl
import json
import os
import re
import select
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone

SOCK = os.environ.get("HERDR_SOCKET_PATH") or os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "herdr", "herdr.sock"
)
OUT = os.environ.get("CLAUDE_TELEMETRY_DIR") or os.path.expanduser("~/.claude/telemetry")
STATE = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "herdr-telemetry")
GIVE_UP_S = 600       # exit when the socket refused every connection for this long
SNAPSHOT_S = 3600     # rebuild (and log `panes`) at least this often
RETRY_S = 60          # retry a failed status rebuild after this long
REPEAT_S = 3600       # log an error that still holds again after this long
STATUS_TRIES = 10     # subscribes per rebuild, each one after dropping a missing pane

GLOBAL = [
    "pane.focused", "tab.focused", "workspace.focused",
    "pane.created", "pane.closed", "pane.exited", "pane.agent_detected",
    "tab.created", "tab.closed", "workspace.created", "workspace.closed",
]
REBUILD_ON = {"pane_created", "pane_closed", "pane_exited", "pane_agent_detected"}


class AckError(ConnectionError):
    """herdr answered a subscribe with something other than subscription_started."""

    def __init__(self, tag, ack):
        super().__init__(f"{tag}: {ack}")
        self.ack = ack


class ErrorLog:
    """Decide when to log an error: the first time, when it changes, and every
    `repeat_s` while it holds. A retry loop that hits the same error every few
    seconds then shows in the log once an hour instead of never."""

    def __init__(self, repeat_s=REPEAT_S):
        self.repeat_s = repeat_s
        self.last = None
        self.at = None

    def should_log(self, err, t):
        if err != self.last or t - self.at >= self.repeat_s:
            self.last, self.at = err, t
            return True
        return False

    def clear(self):
        self.last = self.at = None


errors = ErrorLog()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def emit(rec):
    rec = {"ts": now(), **rec}
    path = os.path.join(OUT, f"herdr-{rec['ts'][:10]}.jsonl")
    with open(path, "a") as f:
        f.write(json.dumps(rec, separators=(",", ":")) + "\n")


def log_error(e):
    err = f"{type(e).__name__}: {e}"[:300]
    if errors.should_log(err, time.monotonic()):
        try:
            emit({"ev": "logger_error", "data": {"error": err}})
        except OSError:
            pass


def subscribe(subs, tag):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(5)
        s.connect(SOCK)
        req = {"id": f"telemetry-{tag}", "method": "events.subscribe", "params": {"subscriptions": subs}}
        s.sendall((json.dumps(req) + "\n").encode())
        f = s.makefile("rb")
        ack = json.loads(f.readline() or b"{}")
    except BaseException:
        s.close()
        raise
    if ack.get("result", {}).get("type") != "subscription_started":
        s.close()
        raise AckError(tag, ack)
    s.settimeout(None)
    return s, f


def missing_pane(ack):
    """The pane id in a `pane_not_found` error ack, else None."""
    e = (ack or {}).get("error") or {}
    if e.get("code") != "pane_not_found":
        return None
    m = re.search(r"pane (\S+) not found", e.get("message") or "")
    return m.group(1) if m else None


def subscribe_status(ids, sub, tries=STATUS_TRIES):
    """Subscribe to status changes for `ids` through `sub(ids)`. A pane that closed
    after the pane list makes herdr refuse the whole subscribe: drop the pane the
    error names and try again, up to `tries` times. Returns (sub's result, ids
    subscribed), or (None, []) when no pane is left; raises the last error when
    a refusal names no pane on the list or the tries run out."""
    ids = list(ids)
    for _ in range(tries):
        if not ids:
            return None, []
        try:
            return sub(ids), ids
        except AckError as e:
            gone = missing_pane(e.ack)
            if gone not in ids:
                raise
            ids.remove(gone)
    raise ConnectionError(f"status: still refused after {tries} tries, {len(ids)} panes left")


def status_sub(ids):
    return subscribe([{"type": "pane.agent_status_changed", "pane_id": i} for i in ids], "status")


def socket_answers():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    try:
        s.connect(SOCK)
        return True
    except OSError:
        return False
    finally:
        s.close()


def panes():
    out = subprocess.run(["herdr", "pane", "list"], capture_output=True, text=True, timeout=10).stdout
    return json.loads(out)["result"]["panes"]


def snapshot(last_status):
    ps = panes()
    keep = ("pane_id", "tab_id", "workspace_id", "agent", "agent_status", "cwd", "focused")
    rows = []
    for p in ps:
        row = {k: p.get(k) for k in keep}
        row["session"] = (p.get("agent_session") or {}).get("value")
        rows.append(row)
        if p.get("agent_status"):
            last_status.setdefault(p["pane_id"], p["agent_status"])
    emit({"ev": "panes", "data": rows})
    return [p["pane_id"] for p in ps]


def run():
    last_status = {}
    g, gf = subscribe([{"type": t} for t in GLOBAL], "global")
    errors.clear()
    emit({"ev": "logger_connected", "data": {"version": herdr_version(), "protocol": protocol()}})
    st = stf = None
    rebuild_at = 0.0  # monotonic time of the next status rebuild; 0 = now
    try:
        while True:
            t = time.monotonic()
            if t >= rebuild_at:
                # A failed rebuild keeps the global stream and the old status stream,
                # and tries again in RETRY_S; only the global stream ending stops run().
                try:
                    new, _ = subscribe_status(snapshot(last_status), status_sub)
                except Exception as e:
                    log_error(e)
                    rebuild_at = t + RETRY_S
                else:
                    if st:
                        st.close()
                    st, stf = new if new else (None, None)
                    rebuild_at = t + SNAPSHOT_S  # hourly snapshot keeps the session mapping fresh
            files = [gf] + ([stf] if stf else [])
            ready, _, _ = select.select(files, [], [], max(1.0, rebuild_at - time.monotonic()))
            for f in ready:
                line = f.readline()
                if not line:
                    if f is gf:
                        raise ConnectionError("global stream closed")
                    st.close()
                    st = stf = None
                    rebuild_at = 0.0
                    continue
                msg = json.loads(line)
                # herdr sends pane_focused but pane.agent_status_changed; one spelling
                # keeps the log and its readers simple.
                ev, data = (msg.get("event") or "").replace(".", "_"), msg.get("data") or {}
                if ev == "pane_agent_status_changed":
                    pid, status = data.get("pane_id"), data.get("agent_status")
                    if last_status.get(pid) == status:
                        continue
                    last_status[pid] = status
                elif ev in REBUILD_ON:
                    rebuild_at = 0.0
                    if ev in ("pane_closed", "pane_exited"):
                        last_status.pop(data.get("pane_id"), None)
                if ev:
                    emit({"ev": ev, "data": data})
    finally:
        for s in (g, st):
            if s:
                s.close()


def herdr_version():
    try:
        return subprocess.run(["herdr", "--version"], capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        return None


def protocol():
    try:
        out = subprocess.run(["herdr", "api", "schema", "--json"], capture_output=True, text=True, timeout=10).stdout
        return json.loads(out).get("protocol")
    except Exception:
        return None


def main():
    os.makedirs(OUT, exist_ok=True)
    os.makedirs(STATE, exist_ok=True)
    lock = open(os.path.join(STATE, "lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0  # another logger has it; after a handoff it reconnects by itself
    lock.write(str(os.getpid()))
    lock.flush()
    # Give up on the time since the socket last answered, not since the last
    # connect: a run that lived for days and then failed once must retry.
    last_answer = time.monotonic()
    while True:
        try:
            run()
        except Exception as e:
            log_error(e)
        if socket_answers():
            last_answer = time.monotonic()
        elif time.monotonic() - last_answer > GIVE_UP_S:
            return 0
        time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
