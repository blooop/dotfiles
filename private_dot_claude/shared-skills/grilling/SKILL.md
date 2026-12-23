---
name: grilling
description: Grill the user relentlessly about a plan, decision, or idea. Use when the user wants to stress-test their thinking, or uses any 'grill' trigger phrases.
argument-hint: "[one] <plan, decision or idea>"
---

Interview the user relentlessly until you reach a shared understanding. Map this as a **design tree**: every decision branches into the decisions that hang off it.

Work the tree in **rounds**. The **frontier** is every decision whose prerequisites are already settled: the questions you can ask _now_ without guessing at answers you haven't heard yet. Each round, ask the frontier questions that shape the most of the tree, up to the round size, and give your recommended answer to each. Then wait for the user's answers before the next round.

## Round size

- **Default: at most 5 questions, and at most about one page.** When the questions are long, ask fewer. Hold the rest of the frontier for the next round, and end the round with one line that says how many are held.
- **`one`: exactly 1 question per round.** Use it when the argument starts with `one`, or when the user asks in any words for one question at a time.

The user can switch between the two at any point; keep the tree and carry on.

## Format

```
❓ **Q1** - **<question title>**: <question body, might be multiple paragraphs, including multiple choices>

➡️ <your recommended answer>

---

❓ **Q2** - **<question title>**: <question body, might be multiple paragraphs, including multiple choices>

➡️ <your recommended answer>
```

Word each question so "yes" accepts your recommended answer. Number questions continuously through the session: a new round carries on from the last number, and a question asked again keeps its number.

## Between rounds

Each round the user answers reshapes the tree: settled decisions push the frontier outward and unblock questions that depended on them. Recompute the frontier, held questions included, and ask the next round. A question whose answer depends on another question still open in this round belongs to a _later_ round, not this one. A question the user skipped is still open: ask it again.

Finding _facts_ is your job, never the user's. When a frontier question needs a fact from the environment (filesystem, tools, etc.), dispatch a sub-agent with a fresh context window to find it; don't ask the user for anything you could look up yourself. The _decisions_ are the user's: put each to them and wait.

The session is done when the frontier is empty: every branch of the design tree visited, every fact looked up, nothing held or silently assumed. Do not act on it until the user confirms you have reached a shared understanding.
