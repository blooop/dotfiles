#!/usr/bin/env bash
# Table test for run-script-check.sh (a Stop hook). Each row is an expected verdict and
# the text of the turn's last assistant message, put in a canned transcript.
# Run: hooks/tests/test-run-script-check.sh [path/to/run-script-check.sh]
#
# HOME is a throwaway directory that holds ok.sh (executable), noexec.sh (mode 644) and
# no missing.sh. Verdicts: `block` = {"decision":"block"} on stdout, `none` = silence.
#
# Decisions the table records:
#   - A line that asks the user to run (run/type/execute/start/paste) a missing or
#     non-executable ~/...sh blocks once; an executable one is silent.
#   - A line that is only the path (`~/x.sh`, in backticks or a code block) counts as an ask.
#   - A path named without an ask ("I deleted ~/missing.sh") is silent.
#   - `bash ~/noexec.sh` needs no execute bit.
#   - Only the text after the last user entry counts: an earlier message is ignored.
#   - stop_hook_active true is silent (the loop guard).

hook=${1:-"$(dirname "$0")/../run-script-check.sh"}
[ -x "$hook" ] || hook="$(dirname "$0")/../executable_run-script-check.sh"
hook=$(realpath "$hook")

tmp=$(mktemp -d "${TMPDIR:-/tmp}/run-script-check-test.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
home="$tmp/home"
mkdir -p "$home"
printf '#!/bin/sh\necho ok\n' > "$home/ok.sh" && chmod 755 "$home/ok.sh"
printf '#!/bin/sh\necho no\n' > "$home/noexec.sh" && chmod 644 "$home/noexec.sh"

cases=(
  'block|Run `~/missing.sh` in your shell.'
  'block|Please run ~/noexec.sh and tell me what it prints.'
  'block|Type this:\n\n```\n~/missing.sh\n```'
  'block|`~/missing.sh`'
  'none|Run `~/ok.sh` in your shell.'
  'none|Run `bash ~/noexec.sh` in your shell.'
  'none|I deleted ~/missing.sh since it is no longer needed.'
  'none|All done. No script to run.'
  'none|Run the tests with `pytest`.'
)

pass=0
fail=0

transcript() {  # $1 = final text; an older message names a missing script too
    local t="$tmp/t.jsonl"
    {
        jq -nc '{type: "user", message: {role: "user", content: "go"}}'
        jq -nc '{type: "assistant", message: {role: "assistant", content: [{type: "text", text: "Run ~/old-missing.sh"}]}}'
        jq -nc '{type: "user", message: {role: "user", content: [{type: "tool_result", content: "x"}]}}'
        jq -nc '{type: "assistant", message: {role: "assistant", content: [{type: "thinking", thinking: "hm"}]}}'
        jq -nc --arg t "$1" '{type: "assistant", message: {role: "assistant", content: [{type: "text", text: $t}]}}'
    } > "$t"
    printf '%s' "$t"
}

run() {
    local want=$1 text=$2 active=${3:-false} t out rc got
    t=$(transcript "$(printf '%b' "$text")")
    out=$(jq -nc --arg p "$t" --argjson a "$active" \
        '{hook_event_name: "Stop", transcript_path: $p, stop_hook_active: $a}' |
        HOME="$home" "$hook")
    rc=$?
    got=none
    [ "$(printf '%s' "$out" | jq -r '.decision // empty' 2>/dev/null)" = block ] && got=block
    if [ $rc -eq 0 ] && [ "$got" = "$want" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL want=$want got=$got exit=$rc active=$active: $text"
    fi
}

for row in "${cases[@]}"; do
    run "${row%%|*}" "${row#*|}"
done

# The loop guard: a second stop in the same turn is silent.
run none 'Run `~/missing.sh` in your shell.' true

# Bad input never fails.
for bad in '' 'not json' '{}' '{"transcript_path":"/nonexistent/t.jsonl"}'; do
    printf '%s' "$bad" | HOME="$home" "$hook" >/dev/null 2>&1
    rc=$?
    if [ $rc -eq 0 ]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "FAIL bad input '$bad' exit $rc"; fi
done

echo "run-script-check: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
