#!/usr/bin/env python3
# Stop: when the final message tells the user to run a `~/....sh` script, check that the
# script is there and executable.
#
# The user runs commands an agent prepares as a script in the home directory (they type
# `~/x.sh`), since a pasted multi-line command breaks. An agent that says "run ~/x.sh"
# before it wrote the file, or without chmod +x, hands the user an error instead of a
# step. This hook reads only the last assistant message of the turn. If a `~/...sh` path
# that the message asks the user to run is missing or not executable, it returns
# {"decision": "block", "reason": ...}, which makes the agent continue and fix it.
#
# Loop guard: when stop_hook_active is true (the agent already continues because of a
# Stop hook) it is silent, so it fires at most once per turn. It never blocks a tool call.
# No network; it reads the tail of the transcript only. Any error means silence.
#
# A path checked here is the path on the machine the agent runs on. An agent in a
# container that writes the script to a home directory the user's shell does not see
# passes this check and still fails the user: this hook cannot see that case.

import json
import os
import pathlib
import re
import sys

TAIL = 400_000
# `~/x.sh`, `~/bin/fix-it.sh`; not a path inside a longer path (`a~/x.sh`, `/~/x.sh`).
SCRIPT = re.compile(r"(?<![\w/~.-])~/[\w./-]*\w\.sh\b")
# A line that asks the user to run something.
ASK = re.compile(r"\b(run|type|execute|start|paste)\b", re.I)
# `bash ~/x.sh` / `sh ~/x.sh` does not need the execute bit.
VIA_SHELL = re.compile(r"\b(?:ba|z)?sh\s+$")
REASON = (
    "run-script-check: your last message tells the user to run {items}. Write the "
    "script and `chmod +x` it now, check it with `ls -l`, then end the turn again. If "
    "you did not mean the user to run it, say so in one line."
)


def last_assistant_text(path: pathlib.Path) -> str:
    """Join the text blocks after the last user entry (prompt or tool result)."""
    with path.open("rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - TAIL))
        lines = f.read().decode("utf-8", "replace").splitlines()
    texts: list[str] = []
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        kind = entry.get("type")
        if kind == "user":
            break
        if kind != "assistant":
            continue
        content = (entry.get("message") or {}).get("content") or []
        if isinstance(content, str):
            texts.append(content)
            continue
        for block in reversed(content):
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(block.get("text") or "")
    return "\n".join(reversed(texts))


def problems(text: str) -> list[str]:
    found: dict[str, str] = {}
    for line in text.splitlines():
        hits = list(SCRIPT.finditer(line))
        if not hits:
            continue
        bare = line.strip().strip("`").strip() in {h.group(0) for h in hits}
        if not (bare or ASK.search(line)):
            continue
        for h in hits:
            rel = h.group(0)
            if rel in found:
                continue
            p = pathlib.Path(os.path.expanduser(rel))
            if not p.is_file():
                found[rel] = f"`{rel}`, which does not exist"
            elif not VIA_SHELL.search(line[: h.start()]) and not os.access(p, os.X_OK):
                found[rel] = f"`{rel}`, which is not executable"
    return list(found.values())


def main() -> None:
    try:
        data = json.load(sys.stdin)
        if data.get("stop_hook_active"):
            return
        path = data.get("transcript_path")
        if not path:
            return
        bad = problems(last_assistant_text(pathlib.Path(path)))
        if not bad:
            return
        print(json.dumps({"decision": "block", "reason": REASON.format(items="; ".join(bad))}))
    except Exception:  # noqa: BLE001 — advice only; never fail the stop
        return


main()
