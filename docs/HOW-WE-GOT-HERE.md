# How we got here: the AI software factory, Dec 9–23, 2026

This file explains **why** the factory looks the way it does: what we tried, what we measured,
what we decided and what is still open. Read it before changing the design.

- **Author:** Kaushik (technical co-founder), with Claude Code as pair.
- **Status:** working prototype. Shown at the founders' meeting on Dec 18, 2026; moved to Claude Code on Team seats on Dec 23 (step 11).
  Deb's briefing (*AI Software Factory: Two Architectures*) was a proposal for discussion, not a
  final decision. Nothing here is final until the founders agree.
- **Labels used below:** **Decided** (Kaushik decided, within the prototype) ·
  **Proposal** (needs the founders / Deb) · **Open** (not decided yet).

---

## 1. The goal

- The factory turns a **brief** (a written feature request) into a **reviewed pull request** on
  the product repo. Agents write almost all the code; humans decide what to build and what to merge.
- Provenant (the AI governance product) is what the factory builds. In this prototype,
  `provenant-test` is a small stand-in: a FastAPI gateway that blocks prompts containing secrets
  or personal data before they reach an AI provider.
- The question we had to answer was **not** "seats or API keys" (Kaushik decides cost separately).
  It was: **what does OpenHands add over plain Claude Code, and can we demo a lean factory?**

## 2. The design today, in one picture

```
Founder ──/new-brief──▶ brief PR ──merge──▶ briefs/ on main (product repo)
                                              │
factory_run.py plan     (planner: Opus, read-only, in Docker) ─▶ PLAN.md + review
factory_run.py approve  (a human types "approve"; GitHub login + plan hash recorded)
factory_run.py build    ┌ tester  (Sonnet, may change only tests/) ─▶ commit 1: tests
                        └ builder (Sonnet, may not change tests/)  ─▶ commit 2: code
host (not the agent):   runs tests + coverage, pushes factory/<run>, opens the PR
GitHub:                 CI "tests" (required) · PR-Agent review (advisory) · humans merge on a call
```

Two repos (both public test repos under the `kaushikprasathr` account):

| Repo | Holds | Changes through |
|---|---|---|
| `factory-test` (this one) | The factory: `factory_run.py`, README, this file | PRs; Kaushik maintains it |
| `provenant-test` | The product, its knowledge (`AGENTS.md`, `docs/`), briefs, tests, CI | Brief PRs and factory PRs |

---

## 3. What happened, step by step

### Step 0: Study (Dec 9–11)
- We read Deb's briefing section by section. It describes two designs: **Design 1** (OpenHands-based,
  quicker to prove) and **Design 2** (heavier, more isolation and orchestration).
- **Proposal:** start with Design 1, move to Design 2 patterns only when a concrete need appears
  (isolation, audit, recovery), not because of complexity alone.
- Deb had already said the first MVP runs on **Railway**, later Google Cloud or AWS. We kept that.
- **Knowledge proposal:** product knowledge lives **in the product repo** (`AGENTS.md`,
  `docs/knowledge/`, `docs/decisions/`, `docs/features/`), reviewed through PRs. Every run starts
  from the latest `main`, so week 2 automatically knows week 1. Run data that is not code
  (plans, approvals, costs, logs) goes to a factory database later.

### Step 1: Which agent writes the code? (E1, E1b, Dec 12)
- **E1:** Agent Canvas (OpenHands' app) driving **Claude Code** on a Team seat, brief "block an AWS key".
  Worked, but it is just Claude Code with another screen; it proves nothing about OpenHands.
  Surprise: the app silently used the *personal* Claude account and its model settings.
  → **Lesson:** a factory must pin account, model and config per run, never inherit the laptop's defaults.
- **E1b:** the **OpenHands agent** with an API key, same brief, same model (Sonnet).
- **Result:** with the same model, the code was nearly identical. **The model matters, not the
  agent loop.** So OpenHands' value has to come from its *platform* features. We tested those next.

### Step 2: A factory script on the OpenHands SDK (E2, E3, Dec 12)
- We wrote `factory_run.py` (Python, OpenHands SDK 1.68, Docker image pinned to `1.68.0-python`).
- **Plan / approve / build** with a hard gate:
  - The **planner** gets only read and plan-file tools, so it *cannot* edit code (enforced by its
    tool set, not by asking nicely). Verified: the repo was unchanged after planning.
  - `build` refuses without a recorded approval of that **exact plan** (SHA-256 of `PLAN.md`).
  - The approver is taken from the **logged-in GitHub CLI account**, not a typed name or git
    config (anyone can edit those).
- **Host does all Git and GitHub work.** The agent runs in Docker and never gets the GitHub token,
  so it cannot push or merge.
- **Model per stage (Decided):** Opus plans, Sonnet codes.
- **E3b:** a second brief (phone numbers) built on top of the first: the planner read the existing
  code and extended it. Week 2 builds on week 1 works.

### Step 3: Real GitHub loop (E4, Dec 12–15)
- Kaushik created the two repos. Branch protection needs a paid plan for private repos, so
  **Kaushik made both test repos public** (they contain no secrets).
- Branch protection on `main`: PR required, no force-push, CI `tests` must pass, branch must be up
  to date. Required approvals = 0 for now, because one account cannot approve its own PR.
- **Parallel work (Decided):** two founders may run the factory at the same time, so each feature
  lives in its **own files**: one rule module per feature (discovered automatically), one test file
  per brief, integration tests that check all rules together, dated brief names
  `YYYY-MM-DD-name.md`. Decision record: `provenant-test/docs/decisions/0002`.
- **Self-approval (Decided):** a founder may approve their own run; the approver and a
  `self_approval` flag are always recorded and shown in the PR.
- The factory refuses to run unless both checkouts are clean and equal to `origin/main`, so
  everyone runs the latest factory.
- **First full loop:** brief 003 (block email) → plan → approve → build → PR #3 → CI green →
  merged by Kaushik. Build cost $0.08.

### Step 4: Testing OpenHands' platform claims (Dec 15)
Four capability tests (scripts in the playground `sdk-lab/cap_*.py`):

| Capability | Result |
|---|---|
| **Budget limit** stops a run | ✅ Stopped at $0.051 with a $0.05 limit. Checked between steps, so it can overshoot by one call. The factory now records `over_budget` instead of crashing (factory PR #3). |
| **Several agents** (lead + tester + reviewer) | ✅ Delegation works; hooks enforced "reviewer is read-only" and "tester edits only tests/". Sub-agents' inner steps are not in the parent log. |
| **Approval for risky actions** (ConfirmRisky) | ✅ `rm -rf data` was rated HIGH, paused and rejected; harmless commands ran. The rating comes from the model. |
| **One shared server** for both founders | ⚠️ Works, but **no isolation**: each user's agent could read the other's files. One container per run is needed. |

### Step 5: Why OpenHands (conclusion of steps 1–4)
Compared with using Claude Code by hand:
- **Wins for OpenHands:** Docker sandbox in one line; **enforced** limits (planner tool set,
  hooks, budget stop); structured event log with costs per stage; free model choice per stage
  (via LiteLLM).
- **No difference:** code quality with the same model.
- **Claude Code is better** for working by hand.
- **Ours either way:** the workflow itself (briefs, approvals, GitHub, run records). OpenHands has
  no built-in factory workflow.
- **Not compared:** the Claude Agent SDK, a credible alternative engine.

### Step 6: Who approves what (Proposal for Deb)
- Two kinds of approval: the **factory's plan approval** (recorded in the run) and the
  **GitHub PR approval** (not tested yet: needs a second account).
- **Factory repo:** Kaushik builds and maintains it; PR + CI, no second approver.
- **Product repo:** merges happen on a **joint call** with Kaushik and Vishal; Deb can join any call.
  Target: 1 approval from someone other than the author, stale approvals dismissed on new commits.
- Personal GitHub accounts for humans; a separate factory identity (ideally a GitHub App) opens PRs.
- The organization (The Deb Corporation) owned by Deb.

### Step 7: Better briefs (Dec 15)
- **Problem:** briefs were free text; the planner had to guess.
- **`/new-brief` skill** (in `provenant-test/.claude/skills/new-brief/`), adapted from Matt Pocock's
  MIT "grilling" skill: it interviews the founder in rounds, proposes a recommended answer for each
  question, then writes the brief from a template.
- **Template** (`briefs/TEMPLATE.md`) follows the fields in Deb's briefing section 3.2: intent, users,
  modules, requirements, tenancy, security, non-functional needs, stack, **numbered acceptance
  criteria `AC-n`**, out of scope, assumptions, open questions (must be "None").
- `scripts/check_briefs.py` runs in CI and rejects incomplete briefs.
- **Tests are named `test_acN_…`** so every requirement traces to a test.
- **Versioning:** the same feature changing gets `version: 2` in the same file; a new feature or a
  later bug gets a new brief file.
- **Review before approve** (factory PR #4): `approve` shows how many AC the plan covers and warns
  when planning used ≥80% of its budget; you must type `approve`. Plan and build budgets are separate.
- **First structured brief** (credit cards, 13 AC): plan 13/13, 65 tests, PR #6 merged.

### Step 8: How many agents? (Decided for the prototype)
- **Three agents in a fixed order, run by the factory script:** planner → tester → builder.
  Not a "lead agent" that decides on its own: a fixed sequence is predictable and easy to audit.
- **Review stays outside OpenHands** (PR-Agent + humans), see step 9.
- **Repair is not a fourth agent:** failures go back to the builder, at most 2 rounds, then a human.
- Rule: add an agent only when a real run shows a gap a deterministic check cannot catch.

### Step 9: Choosing an AI reviewer: PR-Agent (E6, Dec 15)
**How we found it:** Deb's briefing lists tools to evaluate for each check; for code review it names
**PR-Agent** (AI PR review) and **Reviewdog**. We test each tool before it joins the design.

**How we tested it (the method we use for every tool):**
1. Plant known problems in a PR whose tests all pass (so only a reviewer can catch them).
   PR #7 "Block IBAN numbers" had 6: logs the raw IBAN (P1), edits a shared file and keeps every
   prompt in memory (P2), a test that accepts any outcome (P3), a missing test and a pattern that
   can't match spaces (P4), a pattern so loose it blocks "Order AB12" (P5), a missing feature doc (P6).
2. Set a pass bar **before** looking: catch ≥4/6 including both data leaks, little noise,
   under a minute, under ~$0.10 a review.
3. Run it, score it against the answer key, record the result.

**Results:**

| Run | Score | Notes |
|---|---|---|
| Local, `AGENTS.md` as context | 5/6 | 17 s, one model call, each finding with a fix |
| Local, plus all our docs | 5/6 | No better: `AGENTS.md` alone is enough |
| GitHub Action, `/review` comment | 5/6 | Inline comments on the exact lines |

- **Missed:** P6, the missing feature doc. A missing file is not in the diff, so an AI reviewer of
  diffs can't see it. → a deterministic CI check is the right tool for that.
- **Its first review was of its own workflow** and found a real hole: the repo is public, so
  anyone could comment `/review` and spend our API key. Fixed: only owner, members and
  collaborators can trigger it.
- On later PRs it found real gaps in a brief Claude drafted (an IBAN followed by another group of
  four would slip through), plus one false alarm.
- **Cost:** about 2–3 cents a review (estimated from usage; ~3k tokens in, ~1k out).

**Decision (Decided, Dec 15): adopt PR-Agent as an advisory reviewer** on product PRs
(`.github/workflows/pr_agent.yml`, pinned to v0.51.0, Sonnet 5.5).
- **Advisory** = it comments; it does not block the merge. Humans weigh its comments on the merge call.
- **Why not blocking:** it has false positives, no clear pass/fail, and blind spots. Rule:
  **checks that are always right block; AI review advises.**

### Step 10: Tools for the agents, and the tester stage (E7, Dec 15)
- OpenHands 1.68 loads `SKILL.md` skills (the same format as Claude Code) and MCP servers, so
  popular tools fit. We listed candidates per agent (see the artifact's "Agent toolkit" table):
  Context7 and a plan skill for the planner; **pytest-cov, Hypothesis, mutmut** and a TDD skill
  for the tester; Ruff, Pyright and a debugging skill for the builder.
- **Why the tester first:** when the builder writes its own tests, they can be weak (like planted P3).
  A separate tester writes tests from the **brief** before any code exists.
- **Built** (factory PR #5): the tester may change only `tests/` (a hook blocks other edits, the host
  re-checks); its tests are committed first; the builder may not change `tests/`. The PR shows
  both commits, AC coverage, coverage % and cost per stage. Hypothesis and pytest-cov were added
  to the product repo (PR #9).
- **Experiment:** a new IBAN brief (PR #10, 10 AC) whose examples include the PR #7 traps.
  Run `20261215-211427-17d7` → PR #11.

| Stage | Result | Cost |
|---|---|---|
| Planner | All 10 AC | $1.40, 6.5 min |
| Tester | 44 tests (121 cases), all 10 AC, only `tests/` touched, used Hypothesis by itself | $0.50, 4 min |
| Builder | Made them pass without touching tests; 192 tests, 100% coverage | $0.12, 41 s |

- **Scoring the tests:** we swapped the builder's rule for 7 deliberately wrong rules
  (loose AB12 pattern, ignores spaces, swallows the next group, no checksum, no boundary,
  first candidate only, accepts lowercase). **The tests failed on all 7.**
  **mutmut:** 62 of 65 code changes caught; the other 3 behave identically to the real code.
- **Caveat:** the brief listed the traps as examples. This shows the tester **follows a good brief
  faithfully**; it does not yet show it finds traps the brief never mentions.
- The run also exposed two reporting bugs (fixed in factory PR #6): the plan check missed
  "AC-1 to AC-10", and the before-code check miscounted when tests import the not-yet-written rule.

---

### Step 11: No API key: Claude Code on Team seats (Dec 18–23)

- **Why:** after the Dec 18 meeting, Deb asked for a factory without separate API keys (his guide *AI Software Factory: Team Plan, No API Key*), using our $20 Team standard seats. The guide was input, not a decision.
- **Options:**
  - A: OpenHands driving Claude Code (`ACPAgent`). Rejected: it auto-approves every action, so our tool presets and hooks no longer apply, and it goes through the Agent SDK, which should use API keys.
  - **B: our script + Claude Code headless (`claude -p`) in Docker.** Chosen.
  - C: Deb's guide as written, one Claude session running subagents. Not tested: the steps would be enforced by a prompt, not by code.
- **B in the playground (Dec 20):**
  - The UK National Insurance number brief went end to end: plan → approve → test → build → PR #17. CI and review passed, and it was merged.
  - Plan 70 s, test 58 s, build 29 s.
  - $0 extra; about 4% of the seat's 5-hour window.
  - Every host check held. Claude Code's permission rules refused 2 shell commands during the run, and both agents switched to their read tools.
- **What replaced what:**

| Job | OpenHands | Claude Code |
|---|---|---|
| Worker | SDK `Agent` + `Conversation` | `claude -p`, started by our script |
| Login | API key | Seat token (`claude setup-token`); the API key is never passed in |
| Sandbox | OpenHands agent-server image | Our `Dockerfile`; repo only; planner mount read-only |
| Planner limits | Planning tools (editor limited to PLAN.md) | Read/Grep/Glob only; reply saved as PLAN.md |
| Plan format | OpenHands planning prompt | `prompts/plan.md` (from the E8 plan skill) |
| Tester / builder limits | Hook on the file editor; host check | Permission rules refuse writes and commands as they happen; host check still runs |
| Budget | Real dollars | Estimated dollars + turn limit + seat limits |
| Run log | SDK events → callback | `stream-json` lines → same `.jsonl` files |

- **AI review (Dec 23):**
  - Claude review (`claude-code-action` on a seat token) replaced PR-Agent: provenant-test #18, #19.
  - On the planted-bug PR #7 it found **6 of 6** (PR-Agent 5 of 6). It found the missing feature doc, because it reads the whole checkout, not only the diff. It also corrected a wrong claim (spaced IBANs are blocked by accident) and found a new real bug (lowercase IBANs get through).
  - Caveat: it uses the newer Sonnet 5.6.
- **Reviewing its own workflow,** Claude review found:
  - the action defaults to "auto" mode, so `--allowedTools` didn't restrict anything;
  - `gh pr comment` could let a prompt injection post the seat token publicly.

  Fixed with strict permissions, a summary posted by a plain workflow step, and a sandbox with secret scrubbing.
- **Result:** no API key is left in the factory or in CI.

## 4. Decisions at a glance

| Decision | Why | Evidence | Status |
|---|---|---|---|
| Our own CLI (`factory_run.py`), not a chat UI | Our code must enforce the steps; a chat app doesn't | E1, E2 | Decided (prototype) |
| Agents are Claude Code headless on Team seats, not OpenHands + API key | No API cost; same workflow; stricter tool limits | Step 11 | Decided |
| Agents run in Docker, pinned image | Same environment on every laptop; isolation | E2 | Decided |
| Planner is read-only by its tool set | Enforced, not requested | E2 | Decided |
| No build without approval of the exact plan; approver = GitHub login | Traceable, tamper-evident approval | E2, E3 | Decided |
| Host does all Git/GitHub; agent never holds the token | Agent can't push or merge | E4 | Decided |
| Opus plans, Sonnet codes and tests | Stronger model where judgement matters, cheaper where tests check the work | E3b, E5, E7 | Decided |
| Knowledge in the product repo, reviewed by PR | Week 2 knows week 1; knowledge reviewed like code | E3b, E4 | Proposal |
| One file per feature; dated briefs | Two founders can work in parallel | Decision 0002 | Decided |
| Self-approval allowed, always recorded | Small team; transparency instead of blocking | Factory PR #2 | Decided |
| Budget per stage; over budget is recorded, not a crash | Cost control | Capability test 1 | Decided |
| Structured briefs with `AC-n`, `/new-brief`, CI brief check | Planner stops guessing; requirements trace to tests | E5 | Decided |
| Three agents in a fixed order: planner → tester → builder | Separate test writer catches weak tests; fixed order is auditable | Capability test 2, E7 | Decided (prototype) |
| Claude review as advisory reviewer (replaced PR-Agent) | 6/6 planted problems on a seat; PR-Agent 5/6 with an API key | E6, step 11 | Decided |
| Deterministic checks block, AI advises | Blocking checks must always be right | E6 (missed file), PR #8 false alarm | Decided |
| Product merges on a joint call; Deb can join | Shared ownership of the product | — | Proposal for Deb |
| Railway first, cloud later | Deb's direction | Deb | Existing direction |
| Run records in Supabase | Shared run history for both founders | — | Proposal |
| Local laptop vs cloud for running agents | — | — | Open |

## 5. Costs we measured

| Run | Plan | Tests | Build | Total |
|---|---|---|---|---|
| Brief v1 (toy repo) | $0.12 | — | $0.07 | $0.19 |
| Brief 003 email | $0.50 | — | $0.08 | $0.58 |
| Credit cards (13 AC) | $0.91 | — | $0.15 | $1.06 |
| IBAN (10 AC, with tester) | $1.40 | $0.50 | $0.12 | $2.02 |
| PR-Agent review | | | | ~$0.02–0.03 each |
| UK NI number, Claude Code on a seat (Dec 20) | $0.38* | $0.17* | $0.09* | $0 billed |

Planning is the most expensive step: it reads the whole knowledge base and writes a long plan.

\* Claude Code's API-equivalent estimate; on a seat nothing is billed. The run used about 4% of the 5-hour seat window.

## 6. How we evaluate a new tool

The rule from Deb's briefing: **one tool per job → test → score → expand.**
1. Plant a known problem the tool should catch (a secret, a weak test, a missing doc…).
2. Write the pass bar before running it.
3. Run it, score it, record noise, time, cost and licence.
4. Keep, swap or drop. Write the result in the backlog table.

## 7. What is still open (next experiments)

- Ruff and Pyright in CI (blocking); AC-n and feature-doc check in CI (blocking).
- Context7 and a plan skill for the planner (compare plans with and without).
- A brief that does **not** spell out its traps, to see if the tester finds them alone.
- `fix` command (next): review findings and CI failures → tester (test changes) → fixer (code) → same PR, max 2 rounds.
- GitHub PR approval with a second account (Vishal); test on Vishal's laptop.
- Two factory runs in parallel; run records in Supabase.
- Security scans from Deb's list (Semgrep, CodeQL, Trivy), Reviewdog, ASSERT, Playwright, Langfuse.
- Seat usage per week once real app work starts.

## 8. Where to find things

| What | Where |
|---|---|
| Factory script and rules | `factory_run.py`, `README.md` (this repo) |
| Product rules for agents | `provenant-test/AGENTS.md`, `docs/knowledge/`, `docs/decisions/` |
| Brief template, brief builder, brief check | `provenant-test/briefs/TEMPLATE.md`, `.claude/skills/new-brief/`, `scripts/check_briefs.py` |
| Claude review workflow | `provenant-test/.github/workflows/claude_review.yml` |
| Agents' Docker image, plan template | `Dockerfile`, `prompts/plan.md` (this repo) |
| Overview with diagrams, comparison table, backlog, agent toolkit | Artifact "AI Factory overview" (Kaushik can share the link) |
| Detailed experiment log, capability scripts, PR-Agent answer key, test scoring script | Kaushik's local playground (`openhands/LEARNINGS.md`, `sdk-lab/`, `pr-agent-lab/`, `tester-lab/`); not in a repo yet |
| PRs referred to above | `factory-test` #1–#10; `provenant-test` #1–#19 |
