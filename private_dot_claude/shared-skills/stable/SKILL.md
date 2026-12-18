---
name: stable
description: Triage kinisi_ros stable promotion, nightly and HIL rig runs — find every hidden error, sort each into transient, already fixed, known flake or real, and name the culprit and owner. Use when asked why stable, the nightly or the hilrig failed, what broke overnight, why a hil-nanopi or HIL run on a PR failed, or given a run link from any of those workflows.
argument-hint: "[run URL or id ...] (default: the latest stable, nightly and HIL runs)"
---

# Stable triage

Take the stable promotion (`stable-promotion.yaml`) and nightly (`ci.yaml`, scheduled)
runs on `main`, and the HIL bench (`hil-bench.yaml`) run that the promotion dispatches, from
"something is red" to one **finding** per error, each with a class, evidence, and an
owner. Check all three every time: each runs checks the others do not, and the HIL
bench is the only one on the physical rig. The deliverable is a report. A fix is a second, separate decision.

A run's conclusion is not evidence. Many steps carry `continue-on-error`, so a green run
can hide a step that exited 1, and a checkout that fails once and passes on retry leaves
only an annotation. Scan every run, green ones too.

## 1. Scan

The alerts for these runs land in the Slack channel `#humanoid-ci-alerts`
(`C0BFU3DUDQT`). When a Slack tool is attached, read the channel's messages since the
last nightly first: an alert names a run to scan in addition to `--latest`, and a thread
reply may already say who is on it. When no Slack tool is attached, say so in the
report and scan `--latest` only. An alert is a pointer, never evidence: the scan is.
Read the channel with no `oldest`: the read is newest first only without it, and with
an `oldest` it returns the oldest page after that time.

The promotion dispatches the HIL bench as a `workflow_dispatch` run on `main`, named
`HIL Bench | stable candidate <sha> (promotion <run id>)`. `--latest` picks the one for
the promotion it scans. When that run has not finished, it says so and scans the newest
finished promotion-dispatched run instead; scan the right one again when it ends.

```bash
D=${CLAUDE_CODE_TMPDIR:-/tmp}/claude-$(id -u)/stable-$(date +%F); mkdir -p "$D"
python3 ~/.claude/skills/stable/scripts/scan_run.py --save-dir "$D" ${ARGUMENTS:---latest} | tee "$D/scan.txt"
```

It prints one finding per `##[error]` line: the job, the step, the step's own result,
whether a retry followed, the log lines before the error (`|`) and after it (`>`).
For a HIL run it also lists the rig's own **concerns** (`!` lines), pass or fail. The
job logs stay in `$D` for grepping; fetch them again only for a run not scanned.
`--latest` keeps a "cancelled" run when any of its jobs finished: one job that hits its
timeout marks the whole nightly cancelled, while Slack still says it passed. A job whose
log gh cannot download is still listed, from its annotations, as `log unavailable`. Done
when every run has its `N finding(s)` line. Zero findings in every run ends the skill:
report that, with the run links.

## 2. Classify

First find the check's **inputs**: the files the failing check itself reads, from the
script or target it runs (an `_INPUT_PATHS` list, a Bazel target's srcs, a digest's
source set). The workflow's `paths:` filter is broader than the inputs; use it only when
the check names no input set.

Give every finding exactly one class, and the evidence that class demands:

- **transient**: the error is infrastructure (a registry or mirror 404,
  `Repository not found` on checkout, a network timeout), and the `>` lines show the
  retry that passed. Evidence: the error line and that retry line. `retried: yes` with
  no passing line after it is not yet transient. An infrastructure error with no retry
  at all is **real**: the defect is the missing retry, and the owner is whoever owns
  that step. Before you accept an infrastructure error, read the `|` lines and the
  saved log above it: BuildKit prints `releasing already released reference` after a
  real `RUN` failure too, and `kinisi_env`'s bake retry then calls the break a
  "transient registry fault". The first `ERROR` in the build output is the cause.
- **already fixed**: a commit on `main` after the run's head touches the inputs, or an
  open PR does. Look in the history first, since a merged fix never shows in a PR
  search: `git log --oneline <head>..origin/main -- <inputs>` in a blobless clone
  (`git clone --filter=blob:none` under `${CLAUDE_CODE_TMPDIR:-/tmp}/claude-$(id -u)/`). Then
  `gh pr list --search "<test or file name>"` for open work. Evidence: the commit or
  PR link.
- **known flake**: an open issue names this test or step. Evidence: the issue link,
  from `gh issue list --search "<test name>"`.
- **real**: none of the above. Find the **culprit**, the commit that first made the
  check fail. The **owner** is that commit's PR author. Evidence: the culprit commit
  and PR links.

Find the culprit with the route that fits the check:

- **A stamp or digest check** (committed hash against a hash of the inputs): find the
  commit that wrote the committed hash with `git log -S '<committed hash>'`, then walk
  first-parent commits after it and report the first that changes the inputs. A run
  history walk is slow here, since the check can stay red for weeks.
- **A test or other check**: walk earlier nightly runs of the same step until one is
  clean. A `continue-on-error` step reports `success` either way, so grep each run's
  log for the check's own pass or fail text. Then run
  `git log <clean head>..<head> -- <inputs>` to narrow it to a commit.
- When the log and history do not settle it, reproduce the check at the culprit and
  at its parent in `dl kinisi-robotics/kinisi_ros@main`.

### HIL runs

A HIL run's `##[error]` says only `bin/kr failed`; the cause is in the `!` concerns.
Scan the newest passing promotion-dispatched HIL run as well, and split the concerns:

- A concern that also appears in the passing run is **standing**: a rig problem that
  every run carries and no run fails on. Report each once, as its own finding, since
  nothing else surfaces it. A concern about motors, the e-stop or anything energised
  goes first in the report, whatever the class of the rest.
- The first concern, in log order, that the passing run lacks is this run's cause.
  Classify it as above. The rig rarely has a culprit commit; when the cause is
  infrastructure, list the recent promotion-dispatched HIL runs that hit the same concern instead:
  `gh api "repos/kinisi-robotics/kinisi_ros/actions/workflows/hil-bench.yaml/runs?event=workflow_dispatch&per_page=20&created=>=<date>" --jq '.workflow_runs[] | select(.display_title | test("stable candidate"))'`.

Done when every finding has one class and a link that backs it. A real finding with no
culprit says so, and names the runs or commits you compared.

After the class, check whether `main` still fails: `git log <fix>..origin/main -- <inputs>`
shows whether the inputs moved again after the fix. Push runs on `main` are often
cancelled by concurrency, so the next nightly or a local run of the check is the
evidence, not a push run.

## 3. Report

One bullet per finding, the link first: safety concerns, then real, standing, known
flake, already fixed, transient. Search for an open issue on each real or standing
finding (`gh issue list --search`) and link it when one exists. Name a run by its
workflow and date, "Stable 2026-09-30", "Nightly 2026-09-30" or "HIL 2026-09-30":

```
- [Nightly 2026-09-30 — Check the collision artifacts against their inputs](<run url>)
  real · hidden by continue-on-error · culprit [#NNNN — title](<pr url>) by @owner
  error: The collision inputs no longer match the committed artifacts
  main: still failing — inputs moved again in [#NNNN — title](<pr url>)
```

Name what hid a finding when the step's own result is `success`: "hidden by
continue-on-error" when the step carries it, "hidden by a retry" when a retry passed.
That is the finding a person reading the run page misses. Add the `main:` line whenever
the fix has already been overtaken. End the skill here unless the user asks for a fix.

## 4. Fix (only when asked)

**Live owner first.** Run `~/.claude/skills/usage-review/scripts/session_find.py <culprit PR | issue | test name> --days 3 --herdr`.
When a live session (a herdr pane that is not done), other than this session and the session that started you, already works on this fix, stop and tell the
user its tab; do not start a second copy.

One fix per real root cause, and only where no open PR already carries it: run the
already-fixed search from step 2 again at this point, since other sessions work in
parallel. When the culprit PR is still open, the fix belongs in that PR; tell its owner
instead of stacking a second one.

A fix, or a ticket that asks for one, removes the root cause. When the root cause is not
known yet, file a diagnosis ticket that names the open question, and do not prescribe a
workaround as its fix: a ticket that says "clear the octomap before each retry" sent two
sessions to the same rejected change ([#13208](https://github.com/kinisi-robotics/kinisi_ros/issues/13208)).
Put what a session learns about the root cause on the issue, not only in a memory: host
and container sessions load different memories.

Build the fix red first with the `tdd` skill: a failing check that reproduces the
finding, then the change that turns it green. The runner is
`dl kinisi-robotics/kinisi_ros@<branch>`, and commits happen inside that container.
Open the PR with the `pr` skill, and link the run and the finding in its body.

### Fixes in subagents

Give each root cause to one subagent, and start no second subagent on a cause that already
has one. A subagent that is resumed keeps its context; start a new one only from a handoff
file, when the old one returned at about 150k context.

The parent waits for long runs, not the subagent. A foreground wait costs the subagent one
full-context turn every 170 s: on 2026-12-15, fix subagents spent about 25M tokens on waits
in one `/stable` session. Put this in each fix subagent's brief, in place of the global rule
that a subagent waits in 170 s foreground calls:

> A wait under 10 min: `~/.claude/scripts/run-wait --timeout 170 --every 30 -- <check>` in
> the foreground, with the Bash `timeout` at 175000. A longer wait (a CI run, an SPRT batch,
> a sim run): write a check script in your scratchpad that exits 0 when the wait is over,
> write your state to your handoff file, and return. Make the last line of your result
> exactly `WAIT <absolute path of the check script> <timeout in s>`. The parent waits and
> resumes you with SendMessage. A local run that you start goes in the background with its
> pid in the check (`run-wait --pid`), so the wait stops when the run dies.

When a result ends in `WAIT <script> <timeout>`, run
`~/.claude/scripts/run-wait --timeout <timeout> --every 120 -- <script>` with
`run_in_background`, end your turn, and resume that subagent with SendMessage when the wait
exits. That subagent has not stalled.
