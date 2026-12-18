---
name: respond
description: Address every unresolved review comment on a pull request — fix the code, push, and reply inline to each thread saying what changed. Use when the user asks to address, respond to, or reply to review comments, or runs `/respond [branch|PR]`.
---

# Respond to review

Take a PR from "has review comments" to "every thread answered, fixes pushed".
One pass, no questions, no waiting on CI.

The argument names the PR — a branch name, a number, or a URL. With no argument,
use the current branch. `git rev-parse --abbrev-ref HEAD` when in doubt; inside
a `dla` container the checkout is already on the right branch.

```bash
PR=$(gh pr view "${ARG:-}" --json number -q .number)
BRANCH=$(gh pr view "$PR" --json headRefName -q .headRefName)
```

Get onto `$BRANCH` before step 1. Run `git worktree list` first: if `$BRANCH` is
checked out in another worktree, work in that worktree. Otherwise `git switch
"$BRANCH"`. Never `checkout -B` it: that moves the branch under the other
worktree (a hook blocks it).

Then name the herdr tab, so a screenful of `dla` sessions is tellable apart.
The line is guarded, so it fires only inside herdr:

```bash
[ -n "$HERDR_ENV" ] && herdr tab rename "$HERDR_TAB_ID" "#$PR ${BRANCH##*/}"
```

The title Claude generates is fixed from the first prompt and cannot carry a
number you had to look up, which is why this happens here rather than there. An
explicit rename pins the tab out of auto-follow. Under herdr the tab name is
separate from agent state — that shows as a sidebar status and a notification
rather than a `⏳`/`✅` composed into the title, so the name stays yours. An
`dla` container does not set `HERDR_ENV` and has no socket to the host, making
the line a no-op, so name the tab host-side there instead.

## 0. Live owner

**Live owner first.** Run `~/.claude/skills/usage-review/scripts/session_find.py <PR> --days 3 --herdr`.
When a live session (a herdr pane that is not done), other than this session and the session that started you, already works on this PR, stop and tell the
user its tab; do not start a second copy.

## 1. Merge base first

```bash
BASE=$(gh pr view "$PR" --json baseRefName -q .baseRefName)
git fetch origin && git merge "origin/$BASE"
```

Before reading a single thread. Two reasons: an `isOutdated` thread is judged on
the file as it will merge, not as it was when the reviewer saw it; and one push
then carries the merge and the fixes together, so every reply points at a branch
that is current. A merge, never a rebase — the reviewer needs to see what moved
since they looked. On conflict, resolve each hunk so both sides keep their intent; one you cannot
resolve confidently stops here and goes in the report. Commit the merge and move
on — the gate runs once, after the fixes, in step 4.

## 2. Collect the threads

Review comments are **threads**, and the REST comment list cannot tell you which
are already resolved. Ask GraphQL:

```bash
gh api graphql -f query='
query($owner:String!,$repo:String!,$pr:Int!){
  repository(owner:$owner,name:$repo){ pullRequest(number:$pr){
    reviewThreads(first:100){ nodes{
      id isResolved isOutdated path line
      comments(first:20){ nodes{ databaseId author{login} body } } } } } }
}' -F owner="{owner}" -F repo="{repo}" -F pr="$PR"
```

Also read the review bodies (`gh pr view $PR --json reviews`) — a request for
changes often lives there rather than on a line.

Work only `isResolved: false`. An `isOutdated` thread still counts: the code
moved, the point may not have. Read the current file before deciding.

## 3. Triage each thread

Three outcomes, and pick one per thread before touching any code:

| | When | What you owe the thread |
|---|---|---|
| **Fix** | The comment is right, or right enough that arguing costs more than changing | The change, plus a reply naming it |
| **Push back** | The comment is wrong, or based on something the diff does not do | A reply with the reason. Do not change the code to make a comment go away |
| **Ask** | Genuinely ambiguous, and both readings imply different code | A reply asking the one question that separates them |

Never silently skip a thread. Every unresolved thread gets a reply.

## 4. Fix

One commit per theme, never one commit per comment when several comments point
at the same defect. Never amend — the reviewer needs to see what moved since
they looked.

Lint only what changed — from the merged base, so the merge is inside the gate:

```bash
pre-commit run --from-ref "origin/$BASE" --to-ref HEAD
```

No `.pre-commit-config.yaml`? Use the repo's lint/format script scoped to the
changed files. If a comment names a missing test, write the test.

Then push. Push **before** replying, so every reply points at code that exists.

## 5. Reply inline

```bash
gh api repos/{owner}/{repo}/pulls/$PR/comments/<databaseId>/replies -f body='...'
```

Reply to the thread's **first** comment id, not the last.

**Keep replies short — one or two sentences.** Say what changed and where, or
why not. That is all.

- Good: `Fixed in a1b2c3d — the clamp now runs before the margin is applied.`
- Good: `Not changing this: the caller already holds the lock (see line 88).`
- Bad: restating the reviewer's point back at them, an apology, a paragraph of
  reasoning nobody asked for, or a diff pasted into prose.

## 6. Resolve — bots only

| Author | Resolve the thread? |
|---|---|
| `github-actions`, `copilot`, `coderabbitai`, any bot | Yes, once answered |
| A human | **Never.** Marking a colleague's thread resolved is their call, not yours |

```bash
gh api graphql -f query='mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{isResolved}}}' -F id=<threadId>
```

## 7. Report

Per thread: file:line, the outcome, and the commit if there was one. Then say
what CI is doing (`gh pr checks $PR` once).

Leave one watch behind, so the user does not have to tell you the CI or review
state: run `~/.claude/scripts/pr-watch $PR` with `run_in_background`, say how
long CI should take, and end the turn. It polls once a minute, for up to 6 h,
and prints why it ended on its first line (its header lists the reasons):

- `ci-failed`: read `gh run view <run-id> --log-failed`, fix the error, push,
  and start the watch again, at most 3 rounds.
- `approved`, `changes-requested`, `ci-green`, `merged`, `closed`: report in one
  or two lines: the state, who reviewed (its `reviews:` line), whether CI is
  green, and every `hold:` line it printed. On `changes-requested`, run this
  skill again.
- `timeout`: stop without a report.

Approval is not a merge instruction. On any result, leave the merge, `gh pr
ready` and auto-merge to the user, who has `/land`. Skip the watch when you are
a subagent or a forked skill (a background exit does not wake you; say in the
report that nothing watches the PR).
