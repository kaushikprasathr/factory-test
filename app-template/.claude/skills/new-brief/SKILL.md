---
name: new-brief
description: Write a new structured feature brief for the AI factory by interviewing a founder, grounded in this repo's knowledge base, then open a brief pull request. Use when a founder wants to propose, write or draft a brief or a new feature for the factory.
disable-model-invocation: true
argument-hint: "<one-line idea, e.g. let an admin invite a colleague>"
---

# New brief

You help a founder turn a rough idea into a structured brief in `briefs/`. The factory
later plans and builds from that brief with no human in the loop, so every decision must
be settled here. You write the brief only: never code, tests, docs/features, or factory
runs, and never approve anything.

The idea: $ARGUMENTS

## 1. Get ready
- Check the founder is on a clean, current `main`: `git status --porcelain` must be empty,
  then `git pull --ff-only`. If not clean, stop and say what is in the way.
- Check `gh auth status` shows the founder's own GitHub login. The brief PR is theirs;
  never use the factory account. Use that login as `author`.

## 2. Learn the context (facts are your job, not the founder's)
Before asking anything, read, or have a sub-agent read and summarise:
- `AGENTS.md`, everything in `docs/knowledge/`, `docs/decisions/`, `docs/features/`.
- All files in `briefs/`, and every open PR (briefs and factory code PRs are both work not yet
  on main): `gh pr list --state open --json number,title,author,files`. Tell the founder which
  open PRs exist and what they change, and do not reuse names, IDs, numbers or files they add.
- If the idea may relate to an open PR, read that PR's feature doc without merging it:
  `git fetch origin <branch>` then `git show origin/<branch>:docs/features/<file>.md`
  (if it has no feature doc, read `gh pr diff <number>`). This changes nothing locally.
  Decide with the founder whether the idea needs that feature in order to work. If it does,
  put it in `builds_on` and tell the founder: the brief can be merged now, but the factory
  will not plan it until that PR is merged.
- For a change to something that exists: its code, tables and tests.
- If nothing is built yet, this is the first brief. It must create the base: a small backend with a `/health` endpoint and a
  first page, each with a test (see `docs/knowledge/architecture.md`). Keep it as small as that allows.
Note anything the idea overlaps with or conflicts with. Never ask the founder for a fact
you can look up.

## 3. Grill the founder, in rounds
Interview approach adapted from Matt Pocock's "grilling" skill
(github.com/mattpocock/skills, MIT License, Copyright (c) 2026 Matt Pocock).

Map the brief as a design tree: each decision opens the decisions that depend on it.
Each round, ask every question whose prerequisites are already settled (the frontier).
Do not ask a question that depends on an answer still open in the same round.

Format each round like this, and word each question so "yes" accepts your recommendation:

```
❓ **Q1** - **<title>**: <question, with choices when useful>

➡ <your recommended answer, grounded in the knowledge base>

---

❓ **Q2** - ...
```

Wait for the answers, recompute the frontier, ask the next round. A typical tree:
1. Intent: what problem, for whom, what does success look like.
2. Behaviour: exact inputs and results, with concrete positive AND negative examples.
3. Edge cases: near-misses, formats, empty or huge input, two people at the same time.
4. Fit with what exists: overlap with existing features or open brief PRs, any decision it
   would contradict.
5. The other fields: which roles may do what, tables and which tenant owns each row, security
   (what must never be logged or returned), non-functional limits, stack changes.
6. Acceptance criteria: each one testable by an automated test. With tenant data, one says that
   another tenant can't see or change it; with roles, one says who is refused.
7. Out of scope, and every assumption you would otherwise make silently.

Push back on vague answers ("make it secure" -> which control, tested how?). If the idea
contradicts a decision in `docs/decisions/`, say so and ask whether to change the idea or
to propose a new decision record. Write a decision record only if the founder says yes.

Stop when nothing is left open. Then summarise the shared understanding in a few lines
and ask the founder to confirm it before you write.

## 4. Write the brief
- File: `briefs/<YYYY-MM-DD>-<short-name>.md` using today's date; lowercase, dashes.
- Copy the structure of `briefs/TEMPLATE.md` exactly. Fill every section; for an
  unaffected section write `No change: <why>`. Remove all `{{...}}` placeholders.
- Acceptance criteria as `- **AC-1**: ...`, one testable statement each.
- `builds_on`: list only the features this one needs in order to work (it extends or calls
  them), by their `docs/features` ID; write `none` if it works on its own. Do not list every
  earlier feature. A feature still in an open PR counts: the factory will refuse to plan until it
  is merged, so tell the founder.
- `Assumptions`: every assumption, labelled. `Open questions`: must be `None.`
- Run `python3 scripts/check_briefs.py briefs/<file>` and fix every problem.
- Show the founder the final brief and wait for their OK.

## 5. Open the brief PR (only after the founder's OK)
- `git checkout -b brief/<short-name>`; add only the brief (and a decision record if
  agreed); commit "Brief: <title>"; push; `gh pr create` with a short summary:
  intent, acceptance criteria count, assumptions, and anything it touches that already exists.
- Switch back to `main`. Tell the founder the PR link and the next step: review and merge
  the brief PR, then run the factory `plan` step on it.
