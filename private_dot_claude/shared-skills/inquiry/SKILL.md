---
name: inquiry
description: Keep a checked ledger while finding a cause, where only a checker (a grep, a command, a person) can mark a claim true, then report only what is established. Use when diagnosing a bug, a failed test or a red CI run, or when a confident wrong answer would cost more than the checks.
---

# Inquiry

Run the investigation through `~/.claude/skills/inquiry/scripts/inquiry.py` (call it `inquiry`
below; `--help` on each subcommand gives its flags). The ledger is the **epistemic state**: what
is claimed, what a checker established, and what is still not known. Your reading of a log is a
claim; only a checker's verdict is a finding.

## Steps

1. **Start.** `inquiry new "<the question>"`, from inside the repo or folder that holds the
   evidence. Done when it prints the ledger path.
2. **Hypotheses.** Add every live explanation with `inquiry claim "<text>"`, and each premise a
   claim rests on with `--depends-on`. Done when each cause you would still accept is a claim.
3. **Move.** Pick the cheapest move that can tell the open claims apart: a read of a file or log,
   then a command or test run, then a slow or costly run, then a person. Record it with
   `inquiry move "<text>" --splits C1 C2 --cost "<cost>"` before you make it.
4. **Check.** Settle claims with `inquiry check <id> grep|cmd|human ...`:
   - `grep --file F --pattern RX [--refute]`: a hit cites the line.
   - `cmd --run "<cmd>" [--expect fail] [--runs N] [--pattern RX]`: exit codes over N runs;
     a mix of pass and fail is a flaky result, and `--expect mixed` claims exactly that.
   - `human --question "<q>"`: needs a terminal, so ask the user to run it as `! inquiry check ...`.
   A refuted claim reopens every claim that depends on it. Repeat steps 3–4 until one claim
   answers the question, or the budget or the cheap moves run out.
5. **End.** `inquiry end answer --answer <id> --next "<move>"` when the answer and its premises
   are supported. Otherwise `inquiry end limits` (the next move needs access or time you do not
   have) or `inquiry end abstain` (the evidence cannot decide). Every end names the next best move.
6. **Report.** Build the user's answer from `inquiry report`: established claims are findings,
   with their citations; open claims are "not known". Run `inquiry verify` first; done when it
   prints `ok`.

## Rules

- The gate is the point: a status comes only from `inquiry check`. Write a guess as an open
  claim, and say "not known" for it in the report.
- An absent line is weak evidence, so a `grep` miss is inconclusive. To refute, find the line
  that shows the opposite, or run the command.
- The ledger lives in `<git root>/.inquiry/`, kept out of `git status`. Starting a new inquiry
  after `end` moves the old ledger aside in the same folder.
