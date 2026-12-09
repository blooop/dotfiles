#!/usr/bin/env bash
# Table test for wait-advice.sh: each row is an expected note and a Bash command.
# Run: hooks/tests/test-wait-advice.sh [path/to/wait-advice.sh]
#
# Verdicts: `token` = a token-advice note, `wait` = a wait-advice note, `none` = silence.
# The hook never blocks, so every row also checks exit 0.
#
# Decisions the table records:
#   - `-e NAME=value` / `--env NAME=value` / `--env=NAME=value` with a *TOKEN* name puts
#     the value in argv, whatever the value is (literal, $(gh auth token), $VAR).
#   - `-e GH_TOKEN` (pass by name) is silent, also next to `-e OTHER=1`.
#   - `GH_TOKEN=$(gh auth token) docker exec -e GH_TOKEN ...` is silent: the prefix sets
#     the environment of docker, not its arguments. So is `export GH_TOKEN=$(...)`.
#   - `$(gh auth token)` as an argument (curl header, --token) gets the note.
#   - A literal token (fake values only here) gets the note anywhere, heredoc body
#     included: the harness runs the whole command as `bash -c '<command>'`.
#   - The token note fires for a background command too; the wait note does not.

hook=${1:-"$(dirname "$0")/../wait-advice.sh"}
[ -x "$hook" ] || hook="$(dirname "$0")/../executable_wait-advice.sh"

cases=(
  'token|docker exec -e GH_TOKEN=$(gh auth token) c gh pr list'
  'token|docker exec -e "GH_TOKEN=$(gh auth token)" c gh pr list'
  'token|docker run --env GH_TOKEN=$(gh auth token) img'
  'token|docker run --env=GITHUB_TOKEN=ghp_FAKE img'
  'token|docker exec -e GITHUB_TOKEN=ghp_FAKE c true'
  'token|docker exec -e GH_TOKEN="$GH_TOKEN" c true'
  'token|curl -H "Authorization: token $(gh auth token)" https://api.github.com/user'
  'token|some-tool --token `gh auth token`'
  'token|GH_TOKEN=ghp_FAKE docker exec -e GH_TOKEN c true'
  'none|docker exec -e GH_TOKEN c gh pr list'
  'none|docker exec -e GH_TOKEN -e OTHER=1 c gh pr list'
  'none|GH_TOKEN=$(gh auth token) docker exec -e GH_TOKEN c gh pr list'
  'none|export GH_TOKEN=$(gh auth token); docker exec -e GH_TOKEN c true'
  'none|gh auth token | docker login ghcr.io -u x --password-stdin'
  'none|docker exec -e GH_TOKEN= c true'
  'none|ls -la'
  'wait|sleep 60'
)

pass=0
fail=0

run() {
    local want=$1 cmd=$2 bg=${3:-false} input out rc got
    input=$(jq -n --arg c "$cmd" --argjson bg "$bg" \
        '{tool_name: "Bash", tool_input: {command: $c, run_in_background: $bg}}')
    out=$(printf '%s' "$input" | "$hook")
    rc=$?
    got=none
    case "$out" in
        *token-advice*) got=token ;;
        *wait-advice*) got=wait ;;
    esac
    if [ $rc -eq 0 ] && [ "$got" = "$want" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL want=$want got=$got exit=$rc bg=$bg: $cmd"
    fi
}

for row in "${cases[@]}"; do
    run "${row%%|*}" "${row#*|}"
done

# Background: the token note still fires, the wait note does not.
run token 'docker exec -e GH_TOKEN=$(gh auth token) c sleep 60' true
run none 'sleep 60' true

# A literal in a heredoc body is still in the harness shell's argv.
run token "$(printf 'cat <<EOF > f\nghp_FAKEFAKE\nEOF')"

# Bad input never fails.
for bad in '' 'not json' '{"tool_input":{}}'; do
    printf '%s' "$bad" | "$hook" >/dev/null 2>&1
    rc=$?
    if [ $rc -eq 0 ]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "FAIL bad input '$bad' exit $rc"; fi
done

echo "wait-advice: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
