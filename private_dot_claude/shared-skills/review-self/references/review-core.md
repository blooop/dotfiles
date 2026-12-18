# Review core

Shared review content for **`review-self`** (fix it yourself) and **`review-other`**
(comment on someone else's PR). The review is identical either way — the same
attack, the same bar, the same findings. Only the **output** differs: commits in
one, a single batched PR review in the other. Nothing in this file decides which;
your skill does.

Read this alongside your skill, not instead of it.

The Spec axis (§5) and the parallel-subagent split are adapted from aihero.dev's
`/code-review`: the brief is theirs, the spec resolution is made deterministic so
nothing is ever asked, and its Standards axis is deliberately **not** a review
axis here: §7 refuses those as findings, and `review-self` applies them instead,
as a `/simplify` pass after the correctness commits — and only when the
invocation asks for it, because that pass is expensive. `review-other` never
raises them at all.

## How to run it: five subagents

Run the review as **five parallel subagents**, so the five kinds of reading do
not pollute each other's context:

- **Defects** — §1, §2, §4. The adversarial read: attack, prove, refute.
- **Types** — §3. Constructive modeling: what states the change now permits.
- **Spec** — §5. Conformance against what was actually asked for.
- **Tests** — §6. The test diff, and the machinery that decides what runs.
- **Mutant** — §6a. One deliberate break of the code, to prove one test can go
  red. The only axis that edits files, so spawn it with `isolation: "worktree"`.

**Count the diff before spawning anything, and let the number pick the split.**
This is the first command of every review, not a judgement made after reading
the stat:

```bash
git diff --shortstat <range> -- . ':(exclude)*.lock' ':(exclude)*-lock.*' ':(exclude)*.snap'
```

Add insertions and deletions, leaving out any generated file the stat shows.
**≤200 lines gets two subagents, not five**: one **Reader** subagent runs
Defects, Types, Spec and Tests in that order and returns one report with a
heading per axis, ≤600 words; Mutant runs beside it as usual, or skips on its
own rule. Above 200, the five listed above. Five fresh contexts each re-reading a
40-line diff and this file is most of what a small review costs — and across 74
runs to 2026-09-30, 36 diffs were ≤200 lines but the Reader split ran twice,
because nothing forced the count. The report states the line count and which
split ran.

**The parent reads `git diff --stat` and the commit list, never the full
diff.** The subagents read the diff; the parent ranks their reports, and a
diff held in the parent is re-read on every turn that follows.

Each subagent gets the diff command, the commit list, the path to this file, and
the section numbers that are its — it reads those sections itself. Pasting them
costs the parent output on every spawn and buys nothing. Each reports at most
~400 words. The four reading axes read only, and Mutant reverts its one edit before it
returns; nothing a subagent finds is fixed by the subagent that found it.

**Each brief also carries the runner, pasted word for word**: the container or
checkout the subagent works in, the one command it builds and tests with, and the
build rule below. A subagent reads only its own sections, so a rule that lives in
another section, or only in your own brief, never reaches it.

> **Build rule.** Every call to the build tool goes through the repo's runner:
> builds, tests, and lookups such as `info`, `query` or `cquery` alike. In
> kinisi_ros the runner is `bm` (`bm test //pkg:target`), and the source of a
> fact is `git grep`, the BUILD file, or `bm test` output. A raw `bazel` call of
> any kind, even `bazel info`, starts a second server under the default output
> base: it holds RAM, `bm shutdown` cannot find it, and a fresh cache root also
> rebuilds the whole tree.

Under `review-dl`, axis agents broke this rule three times in one 14-PR run on
2026-10-19, each time with a lookup (`bazel info`), because the rule sat in §6a
and in the reviewer's own brief, and only Mutant reads §6a.

**Every subagent runs the narrowest test that proves its point**: the one test
target or test file, never the whole package or the suite. A package run is a
gate, and the gate belongs to the skill, once, at the end.

**No subagent polls.** A build or test that fits the Bash tool's 10-minute limit
runs in the foreground under `timeout`. A longer one runs with
`run_in_background` and the subagent ends its turn; the completion notification
wakes it. Each `until`, `sleep`, or `grep`-for-`EXIT=` loop re-reads the whole
context to learn nothing changed. A `Bash true` or `echo waiting` call is the same
poll with one iteration: it waits for nothing. Read a task's output file once,
after its completion notice arrives, never while it runs.

**A notice is final only when it says so.** A task notice that says "the result
below may be interim" means the subagent ended its turn while its own work still
runs: it is not a report. Wait for the final one. A result exists only when a
tool result or a notice delivers it — never write a notice, a test result or a
mutant verdict that no tool gave you, and never summarise a subagent you have
not heard back from as done.

**When this review itself runs as a subagent** (under `review-dl` or any other
dispatcher), the notices of its own subagents can go to the root session, not to
it — the harness may start them async even without `run_in_background`. If a
spawn returns `async_launched`, end the turn and say which axes you wait on, by
name; the dispatcher forwards their reports. Do not post, and do not clean up,
until every axis has a final report.

**Types always runs.** It is not gated on the diff containing a `struct` keyword,
and it is the one axis with no skip condition — every change models something, and
§3 says where to look when there is no new type declaration. **Tests always runs
too**, and a diff that adds no test at all is the case it exists for, not a reason
to skip it. Mutant skips only when the diff adds or changes no test, and says so.
Spec is the other skippable axis, in part: where §5 resolves no spec, Spec runs
only the goal-and-size check (§5a), and the report says so.

**Defects and Tests read the same diff from opposite ends, and that overlap is
deliberate.** Defects hunts the input that breaks the code; Tests asks which new
branches nothing exercises. On a real review the two meet in the middle — the
uncovered branch and the bug sitting in it are one defect and its missing guard.
Where they collide, the parent merges them into a single finding naming the bug
*and* the test that would have caught it, rather than posting the pair. A finding
two axes reached independently is the strongest thing in the report; say that it
was.

The parent aggregates and **ranks correctness first** (§7). A §1–§2 defect outranks
everything. A Types finding that names a reachable illegal state ranks with it — an
illegal state you can construct *is* wrong behaviour on a concrete input; one that
only argues a tighter shape ranks below, above §4. A Tests finding ranks with
correctness when the untested branch is one that ships by default; one that asks for
more coverage of a path already exercised ranks below §4. A surviving mutant
(§6a) ranks with correctness: it proves the one test that claims to guard the
branch guards nothing. A Spec finding ranks by
which of §5's three questions it answers. Do not merge the reports into one list
before ranking, and never let one clean report soften another's finding.

## 1. Read the change, then attack it

Read the diff, then the PR body if there is one — it says what the change is
*for*, and half of all findings are answered there. Then read the **surrounding
code** for everything the diff touches.

Now stop reading for correctness and go looking for the input that breaks it.
"Does this look right" finds nothing; a competent author already read it that
way:

- **Boundaries** — empty, one, exactly full, one past, zero, negative, NaN, max.
- **Error paths** — every early return and `catch`: what state is left behind,
  what does the caller see, is the failure silent?
- **The paths the tests skip.** Diff the new tests against the new branches —
  a branch nothing exercises is where the bug is. Finding the bug there does not
  spend the gap: hand it to §6, which reports the missing test as a finding of
  its own rather than as your evidence.
- **Interaction with what did not change.** Most real defects live here: a new
  caller violating an old function's unstated assumption.
- **Lifetimes and ownership** — dangling reference, use-after-move, iterator
  invalidation, a captured reference outliving its frame.
- **Concurrency** — two of these at once, out of order, one half-failed.
- **Node lifecycle** — for a ROS node the diff adds or changes: which callback
  group each callback lands in and whether two of them may run together, a
  callback arriving on a foreign SDK or network thread touching node state
  unmarshalled, and every subscription, timer, and handle it creates torn down
  on shutdown. The repo's CLAUDE.md usually names the node base class and its
  rules — grade against that, not against raw `rclpy`.
- **Networked paths** — a timeout on every call, what a retry does the second
  time (idempotent, or a duplicate), and what state a partial failure leaves.
- **Schema and wire compatibility** — an old peer, an old recorded log, a
  half-deployed fleet; ROS messages, services, and parameters count. A break is
  half a finding until you name who consumes it.
- **Resources** — unbounded growth, a lock held across I/O, a leak on the error
  path.

Building the branch and running the failing case is the strongest form of this,
and it is available in both modes.

## 2. Prove it, then try to refute it

For each candidate, write the failure as **concrete inputs → wrong result**. "This
could break" is not a finding; "an empty `waypoints` here makes `.front()` UB at
line 214" is. If you cannot name the input, drop it.

Then argue the other side. Go looking for the reason it is **not** a defect: a
guard upstream, an invariant the caller holds, a type that cannot represent the
bad value, a test that already covers it. Read that code — do not assume it is
absent because you have not seen it.

Only what survives both steps is a finding. Where the check is cheap, run it: a
reproduction you have actually seen fail is worth five careful readings.

## 3. Constructive modeling

Run the **`constructive-modeling`** skill in **Review** mode over what the diff
models, and fold its findings in. Two sentinels in one field, a tag beside
parallel fields, `bool success` next to a payload — these are the findings most
worth having and the ones a line-by-line read misses.

This axis runs on every review. A diff that declares no new type still models
state, so where there is no `struct`, `enum`, `class`, `oneof`, `.proto`, or
`.msg` in the diff, look at:

- New or changed **function signatures** — a `str` parameter that is really three
  states, a pair of `bool`s where one is only meaningful if the other is set, an
  argument whose valid range the type does not carry.
- **Return shapes** — a nullable return that means both "absent" and "failed", a
  tuple whose fields go stale relative to each other, an error signalled in-band.
- **Untyped structure** — a dict, JSON blob, config key, or string-keyed state
  machine the diff introduces or grows.
- **New call sites of existing types** — a caller that now constructs a
  combination of fields the old code never produced.

Report, never edit: name the state the change now permits and the field or
argument combination that reaches it. Applying the transformation is the parent's
job, and only where the parent fixes — `review-self` re-runs the skill in *Apply*
mode, `review-other` suggests the shape in a comment and implements nothing.

Scope it to what the diff touches. Do not audit the whole schema because the diff
brushed against it, and do not report a tighter shape you cannot tie to a state
the code can actually reach.

## 4. Comment verbosity

Comments the diff adds or touches are part of the change, and a comment that
restates the code is not a style preference — it is a claim that goes stale and
then lies. Count as findings:

- Narration of what the next line plainly says.
- A comment describing behaviour this diff just changed — now wrong.
- A banner or block header over a three-line function.
- A docstring that repeats the signature without adding a unit, an invariant, an
  ownership rule, or a failure mode.
- A commented-out block, or a `TODO` with no owner and no ticket.

The comments worth keeping say *why*, or name something the types cannot: a
unit, an invariant, a non-obvious constraint, a reference to the bug that forced
the shape. Where code and comment disagree, treat the comment as the defect until
you have proven otherwise.

Scope this to the diff. Do not sweep the file, and do not trade a correctness
finding for a comment one.

**One exception, and it is mandatory: a claim the diff falsifies.** Where the
change makes a stated claim untrue — and especially where the diff itself rewords
that claim in one place — every other copy of it is in scope, wherever it lives:
another file, a test docstring, a config header, a README, a marker description.
Grep the tree for the claim; do not sweep the file for comments. A PR that updates
four copies of a sentence and misses a fifth has left that fifth *false*, and the
copy it missed is usually the one sitting on the test that pins the behaviour —
the first place the next reader looks to find out what the thing is for. The
exception licenses that one grep and nothing else. You are chasing copies of a
claim the diff already changed, not auditing the project's prose.

## 5. Spec conformance

Everything above asks whether the change is correct. This asks whether it is the
change that was asked for, and a diff can pass every other section while building
the wrong thing.

Resolve the spec **deterministically, and never ask**:

1. The ticket the PR closes: `Closes #n`, or the tracker's Development link.
2. Issue references in the branch's commit messages.
3. A spec file the ticket links.

If none of those resolve, report **"no spec available"** and skip this section.
Never infer the spec from the code. A spec reconstructed from the diff grades the
diff against itself, and always passes.

With a spec in hand, three questions:

- **Missing or partial** — a requirement the spec asked for that the diff does not
  deliver. Quote the spec line.
- **Unasked-for behaviour** — scope creep. Quote the hunk, and name what in the
  spec it answers to, if anything.
- **Implemented but wrong** — a requirement the diff appears to satisfy where the
  implementation does not do what the spec meant. This is the most valuable finding
  in the section and the one a §1 read misses, because the code looks deliberate.

A spec finding still has to clear §7. "The spec says X and the diff does Y" is a
finding; "the spec is vague here" is a question for the author, not a defect.

### 5a. Goal and size — always runs

A PR always states a goal, even without a ticket: its title and the first paragraph of
its description (in a stack, the goal of the whole stack — review the stack as one
change, not each PR alone). Write that goal in one line at the top of the report, then
judge two things before any mechanics:

- **Direction** — does the diff move the codebase toward that goal, and is that goal the
  right direction for the area? "The steps are correct" is not a verdict on the change.
- **Size** — does the size fit the goal? A dedupe, cleanup or removal PR that adds net
  lines is a finding: quote `git diff --shortstat` and name the hunks that add the
  lines. Work the review itself adds (new tests, new helpers) counts too; in
  `review-self`, a fix that grows a "make it smaller" PR goes back to the parent as a
  question, not as a commit.

Anything else in the diff that the goal does not need is unasked-for behaviour (above).

(2026-12-17: a review of a two-PR clang-tidy dedupe stack graded its mechanics and
was corrected three times, and `review-self` fixes made the same dedupe PR larger.)

## 6. The test diff, and what decides which tests run

Every section above reads the code. This one reads the tests as a change in their
own right — because they are one, and on most PRs nobody reviews them. Three
questions, and the third is the one that gets skipped.

**Does the new behaviour have a test?** Diff the new tests against the new
branches. A branch that ships by default and is executed by no test is a finding,
stated as the cases to write — input, the branch it reaches, the assertion — never
as "this needs more coverage". A bug fix with no regression test is the same
finding: the test is what stops it coming back, and the repo's own agent
instructions usually say so outright. Where §1 already found the bug in that
uncovered branch, this is the same defect from the other side; say so, so the
parent posts one finding instead of two.

Two shapes hide here, and both are invisible from the production code:

- A **fixture-wide override** pinning a parameter to the one value that disables
  the feature. Every test in the file inherits it, so the shipped default is
  exercised by nothing while the suite looks green and thorough.
- A suite that **holds one input fixed** — a clock that never advances, a
  single-element collection, one device, one robot — leaving every branch that
  depends on it changing dead in the suite.

**Does each new or changed test assert what it appears to assert?** Read the setup
against the assertion, not the test name. The recurring failure is an assertion
that passes on a value the setup never wrote: zero-initialised fields compared
against zero, a default-constructed message, an empty collection matching an empty
expectation. A test over an n-way slice, a stride, or a pair of offsets that
asserts only the first block passes on `0 == 0` and pins nothing — a later
refactor can transpose the offsets and stay green. Finding this means reading the
fixture, which is exactly what a Defects pass aimed at production code does not do.

**Does a change to test selection deliver the coverage it claims?** Markers,
tiers, lanes, gates, `pytest.ini`, `conftest.py`, CI path filters, manifest
generators, allowlists — moving a test between lanes is a change to what runs
before merge, and the justification for it is checkable. Run the machinery rather
than reading it: the repo's manifest or partition check, the lane or tier query,
the marker registry. Then hold the claim in the PR body or the comment against
what the machinery actually does. A justification that does not hold — "a stack
change can break it with the sim untouched", where the gate still defers to
another filter and a stack-only PR runs neither test pre-merge — is a finding,
because the next author applies the rule expecting coverage it does not give.
Where the move is sound, name which cadence actually widened; that is worth
stating so nobody re-derives it.

Report, never fix, the same as every other axis.

## 6a. One mutant

§6 reads the tests. This section makes one of them try to fail: break the code on
purpose — a **mutant** — and run the test that claims to guard it. A test that
goes red **kills** the mutant. A test that stays green lets it **survive**, and a
surviving mutant is proof, not suspicion, that the test pins nothing.

**Exactly one mutant per review.** Each mutant costs a build and a test run, so
spend it on the highest-value candidate and stop:

1. The regression test of a bug fix. The mutant is the fix reverted, test kept.
2. Otherwise, the new or changed test that guards the branch that ships by default
   and carries the most risk: the new guard, the new condition, the new clamp.

Pick the smallest edit that breaks that branch's behaviour: invert the condition,
delete the guard, swap the two offsets, return the old value. An edit that fails
to compile, or that no test can observe, kills nothing and proves nothing; pick
again. Build only the package that holds the test, and run only that test file,
never the suite. Build through the repo's runner, as the build rule in **How to
run it** says, so the worktree reuses the shared build cache and the runner's test
environment. A raw `bazel --output_user_root=<own dir>` gets no disk cache, no
remote cache and no test env, so it rebuilds the whole tree (one link took 4340 s,
and six of them at once hung the host on 2026-10-07) and then the test exits 127
on a missing `libfastcdr.so.2`. In kinisi_ros, call **the worktree's own
`<worktree>/bin/bm test //pkg:target`**: `bm` takes its repo root from its own
path, so that copy builds the worktree. The bare `bm` shell alias runs
`$KINISI_ROOT/bin/bm`, the main checkout, so `bm test` from a worktree tests the
unmutated code and passes. In a throwaway dl workspace you may instead put the
mutant in the workspace's own clone, run `bm test //pkg:target`, and revert it with
`git checkout -- <file>`; check that `git status` is clean after.

**Prove the run reads the worktree before you trust its verdict.** A mutant that
survives is only a finding if the test ran against the mutant: confirm the build
picked up the edited file (the target rebuilt, or the test log shows the worktree
path). An unproven pass is "not run", not "survived".

Report the test, the mutant as a one-line diff, and the result: **killed** (one
line, no finding) or **survived** (a finding, stated as the assertion that would
have killed it). Both verdicts need the test to have run on the mutant and gone
red or green. A mutant checked by reading the assertion, or a test that could not
run, is **not run**, and the report says why. Only the Mutant axis makes a
mutant; a Reader that wants one names it, and Mutant runs it. Revert the mutant
before returning, whatever the result.

The isolated worktree starts at the parent's commit, which is not always the PR
head, so check the head out detached before the first build. A worktree that left
its start commit is not cleaned up for you: run `git worktree remove <path>` and
delete its branch as the last step, after the revert.

## 7. What counts as a finding

| Counts | Does not |
|---|---|
| Wrong behaviour on a concrete input you can name | Style, naming, formatting, import order |
| Silent failure — swallowed error, ignored return, empty `except` | "Consider extracting this" |
| Data loss, corruption, or an unbounded resource | Preference dressed as a rule |
| Race, deadlock, or lifetime/ownership bug | Anything the linter or CI already says |
| Security: injection, secret in the diff, auth bypass | A test you would have written differently, but which passes and asserts something |
| Public API or wire-format break with no migration — named with its consumers | Restating what the diff does |
| A test that asserts nothing, asserts the mock, or pins the implementation so tightly that a behaviour-preserving refactor fails it | Anything you are not fairly confident about |
| A fallback or default that masks a real error instead of surfacing it | Reuse, duplication, dead code — `/simplify`'s, when asked for, and never a finding here |
| An illegal state the types now permit (§3) | "The spec is vague here" |
| A requirement the spec asked for that the diff does not deliver (§5) | A spec you reconstructed from the diff |
| Behaviour the diff adds that no spec asked for (§5) | |
| A comment that narrates, or has gone stale (§4) | |
| New behaviour, or a bug fix, with no test that would have caught it — named as the case to write (§6) | "Needs more test coverage", with no branch named |
| An assertion that passes on a value the setup never wrote — zero-init fields, a default-constructed message (§6) | A test-selection change you would have scoped differently, where the stated reason holds |
| A change to test selection or gating whose stated justification does not hold (§6) | |
| A mutant of the guarded branch that the guarding test lets survive (§6a) | A mutant that failed to compile, or that no test could observe |

The test: **would a competent author change the code because of this?** If the
honest answer is "they would reply 'sure, whatever'", it is not a finding.
