# factory-test

Lean AI software factory (test). It turns a reviewed brief into a reviewed PR on the product repo. The agents are **Claude Code in headless mode** (`claude -p`), running in Docker on each founder's **Team seat**, so there is no API key and no per-token bill.

## Flow
1. **Brief:** in the product repo, run `/new-brief <idea>` in Claude Code. Merge the brief PR.
2. **Plan:**
   ```
   uv run factory_run.py plan --repo ../provenant-test --brief briefs/NNN-name.md
   ```
   - Model: Opus 5.5.
   - Tools: read and search only; the repo is mounted read-only.
   - The plan comes back as the planner's reply, and the factory saves it to `runs/<id>/PLAN.md`.
3. **Approve:** `uv run factory_run.py approve --run <id>`. The approver is your GitHub login.
4. **Build:** `uv run factory_run.py build --run <id>`. Two agents run in Docker (Sonnet 5.6), in a fixed order:
   - **Tester** writes the tests for every `AC-n` from the brief, before any code exists. It may write only under `tests/`, and may run only `uv run pytest`, `uv run ruff check` and Claude Code's built-in read-only commands (such as `cat` and `ls`). The host re-checks that, runs the new tests (those needing the new code should fail), and commits them first.
   - **Builder** writes the code until all tests pass. It may not edit `tests/`, and may run only `uv run …` commands and the same read-only ones. The host re-checks.
   - **Code check:** if the product repo has ruff settings (`[tool.ruff…]` in `pyproject.toml`), the host runs ruff on the new tests before the builder starts, and on the whole repo after it. Fix rounds do the same for new problems.
   - **Type check:** if the product repo has mypy settings (`[tool.mypy]`), the host also runs mypy after the builder and after the fixer, on the files those settings name.
   - **Security check:** if the product repo has `scripts/security_check.py`, the host runs it at the same points. Exit code 0 is clean and 1 means findings. Any other code means it could not run: the run stops without a retry, because an agent can't fix that. Build again once it works.
   - **One retry:** if ruff, mypy, the security check or the tests fail, the factory sends the exact output back to the same agent, once, with the same limits. If it still fails, the run stops and no PR opens. An agent that broke its limits (for example the builder changed `tests/`) gets no retry.
   - **Build again:** after a stopped build, look at what went wrong, then run the same `build --run <id>` command. It uses the same approved plan on a fresh branch (`factory/<id>-2`); the old attempt stays on its local branch and in the run record.
   - The host runs the full suite and coverage, commits the code, pushes `factory/<id>` and opens a PR (two commits: tests, then code).
5. **Review and merge:** CI and Claude review (`claude_review.yml` in the product repo) run on the PR. A human merges.
6. **Fix (when review or CI finds problems):**
   ```
   uv run factory_run.py fix --repo ../provenant-test --pr <N>
   ```
   - The factory lists the open findings: unresolved Claude review comments, failed CI checks (with the end of their log), and `/fix …` notes from the owner, members or collaborators added since the last push. **You choose which to fix.** Your choice is recorded as the approval.
   - **Tester first:** it changes or adds tests for the chosen findings. A code problem gets a regression test that fails now. Findings about formatting, stray edits or missing documents get no test. It may write only under `tests/`; the host commits the test changes first.
   - **Fixer next:** it changes the code until all tests pass. It may **not** change `tests/`. If it thinks a test is missing or wrong, it only proposes it; the proposals are posted on the PR for the next round.
   - The host runs the full suite and pushes to the same branch. Commits carry `Factory-Run`, `Fix-Round` and `Approved-By` trailers. Then it closes the review threads the fixer reports as fixed, so the next round doesn't list them again, and posts a round summary and `/claude-review`. If a problem remains, the reviewer opens a new thread.
   - At most **2 fix rounds** per PR; after that a human takes over. If the tests fail or the fixer touched `tests/`, nothing is pushed.

## Setup (each developer)
1. Install and start Docker Desktop. Install `uv`, `gh` and Claude Code.
2. Build the factory's image once (Claude Code 2.1.353, Python 3.12, uv, Opengrep 2.2.0 and PostgreSQL 16). It takes a few minutes and works on Apple and on Intel/AMD computers. Do it again whenever the version in the image name changes:
   ```
   docker build -t factory-claude:2.1.353-opengrep2.2.0-pg16-npm-pw1.66.1-bl2.0.3 .
   ```
3. Create a seat token with **your own** Team seat:
   ```
   claude setup-token
   ```
   Put it in `./.env` as `CLAUDE_CODE_OAUTH_TOKEN=...` (see `.env.example`; `.env` is gitignored). The token is passed only into the container. `ANTHROPIC_API_KEY` is never passed in, so usage always goes to the seat.
4. Log in to GitHub for the factory with **your own** account:
   ```
   GH_CONFIG_DIR=~/.config/gh-factory gh auth login
   ```
5. Clone the product repo next to this one, and set its push credentials to gh-factory:
   ```
   git config --local credential.https://github.com.helper ''
   git config --local --add credential.https://github.com.helper '!GH_CONFIG_DIR=$HOME/.config/gh-factory gh auth git-credential'
   ```
6. Check everything with `uv run factory_run.py smoke` (about 1 minute). It checks that the seat login works in Docker, that the tester can write in `tests/` and use the test database, and that it is blocked elsewhere.
   - `uv run factory_run.py smoke --retry` makes a real agent do one retry: the factory plants an unused import after the builder's first try and checks that the builder removes it. Run it after changing the retry or the agents' limits.

## Guarantees enforced by the script
- **Up to date:** the factory and product checkouts must equal `origin/main`, so everyone runs the latest factory.
- **Brief reviewed:** the brief must be committed in the product repo.
- **Approval:**
  - No build without an approval of that exact plan (hash check).
  - Anyone may approve, including the person who started the run.
  - The approver's GitHub login and ID, and whether it was a self-approval, are recorded on the run and shown in the PR.
- **Open PRs:**
  - Before planning, the factory lists open PRs on the product repo (work not on main yet).
  - The founder sees them, and the planner is told not to reuse their names, IDs, numbers or new files.
  - The run and the PR record which PRs were open.
- **`plan` refuses, before spending anything,** when:
  - the brief's `builds_on` lists a feature whose `docs/features/<id>.md` is not on main yet (it names the open PR that adds it);
  - you already have an open factory code PR. If the features are independent, re-run with `--parallel` (recorded on the run).

  Other founders' open PRs only produce a warning.
- **Main moved:** if main moved since planning, the build still runs from the planned commit. GitHub then requires the PR to be updated, and CI re-tests the combined code.
- **Two layers of tool limits:** Claude Code's permission rules (`--permission-mode dontAsk` plus an allowed list per stage) refuse anything not allowed as it happens. The host re-checks the result afterwards. Refused actions are recorded on the run and counted in the PR.
- **Tests and checks run in Docker too:** they run code an agent wrote, so the host runs them in a separate container with no login. You don't need the product's tools or a database on your computer.
- **No GitHub token for agents:** the agents never get the GitHub token. The host does all Git and GitHub work.
- **Run records:** stored in `runs/<id>/` (gitignored), with every agent action in `<stage>-events.jsonl`. They will move to Supabase.

## Settings for a product repo
A product repo can describe itself in a `factory.toml` at its root: where its tests are and which commands check it. **Without the file,** the factory assumes one Python app with its tests in `tests/`, and uses Ruff, mypy and `scripts/security_check.py` if the repo has them.

```toml
tests = ["backend/tests/**"]          # only the tester may change these
protected = [".github/**"]            # no agent may change these (factory.toml always counts)
builder_commands = ["uv run"]         # what the builder's commands may start with

[[suites]]                            # one per set of tests
name = "backend"
runner = "pytest"                     # or "vitest" (*.test.ts, *.test.tsx), or "playwright" (*.spec.ts)
command = "uv run --directory backend pytest -q"
folder = "backend"                    # where the command works; file paths are passed relative to it
coverage = "app"                      # optional: the package or folder to measure

[[checks]]                            # run after the builder and the fixer
key = "code_check"                    # a failure stops the run as "code_check_failed"
label = "Code check (ruff)"
command = "uv run --directory backend ruff check"
folder = "backend"
on_test_files = true                  # the tester also runs it, on the test files it changed
file_types = [".py"]                  # optional: which of those files it can check (".py" if left out)
advice = "fix what it finds, don't silence it"   # optional: told to the agents
cannot_run = [2]                      # optional: exit codes that mean "the check could not run"
```

To get a test database, add `services = ["postgres"]` above the first `[[suites]]`:
- A PostgreSQL 16 database then runs inside the container of each agent and of the checks. Its address is in `DATABASE_URL`.
- The factory empties it before every test run and check. Agents can empty it with `reset-db`.
- The product connects as an ordinary user, not an administrator. Administrators skip row-level security, so tests of tenant isolation would prove nothing.

For a frontend, add `npm_folders = ["frontend"]` in the same place:
- The packages in its lock file are installed inside each container. Your own `node_modules` is never used.
- Packages can't run their own install scripts, because harmful packages often use those.
- Call the tools directly (`node frontend/node_modules/eslint/bin/eslint.js`), not through `package.json` scripts: an agent could change a script so that it always passes.

**Starting a new app?** Copy [`app-template/`](app-template/README.md): it holds a complete `factory.toml` and the settings for the checks, and no app code.

- **All commands run from the repo root, one at a time, without a shell.** Use the tool's own option for a folder (`uv run --directory backend`), not `cd`.
- **The factory runs these commands** in its own container, so the file is read from reviewed code on `main`, never from a pull request. A change to it counts only after a founder merges it.
- **A mistake in the file stops the run** before any agent starts.

## Limits and usage
- **Per-stage limits:**
  - Planning `FACTORY_PLAN_BUDGET_USD` (default `2.00`); tests `FACTORY_TEST_BUDGET_USD` (default `1.00`); building `FACTORY_BUILD_BUDGET_USD` (default `1.00`). `FACTORY_BUDGET_USD` sets all three.
  - On a seat these are Claude Code's **API-equivalent estimates** (`--max-budget-usd`), not a bill. They still stop a runaway stage.
  - There is also a turn limit per stage (plan 60, test 60, build 80).
- **Seat usage:** the share of the seat's 5-hour and weekly limits is read from Claude Code's output, recorded per stage, and shown in the PR. If the seat limit is hit, the run stops with status `seat_limit`.
- **A stopped stage does not crash the factory:**
  - The run is recorded as `over_budget`, `seat_limit`, `plan_error`, `test_error` or `build_error`.
  - A stopped plan can't be approved.
  - A stopped build opens no PR. Unfinished work is committed only to the local `factory/<run>` branch, so main stays clean.

## Reviewing a plan

After `plan`, and again at `approve`, the factory prints a review:
- the plan's path and length;
- how many of the brief's acceptance criteria (`AC-n`) the plan mentions, and which are missing;
- a warning if planning used 80% or more of its budget.

`approve` then asks you to type `approve`; anything else leaves the run unapproved. The approval records that you confirmed reading the plan, and any criteria the plan left out.

## Tester stage: what the host checks

| Check | If it fails |
|---|---|
| The tester changed only test files (`tests/`, or the folders in `factory.toml`) (Claude Code refuses other writes; the host re-checks) | `tester_out_of_scope`, no build |
| The tester wrote at least one test file | `no_tests_written`, no build |
| New tests run before the code exists: which fail (expected for new behaviour) and which already pass (fine for "is allowed" cases, suspicious otherwise) | Recorded, shown in the PR |
| Every `AC-n` has a `test_acN_…` test | Recorded, shown in the PR (a human decides) |
| The builder left the tests unchanged | `builder_changed_tests`, no PR |
| The builder left protected files unchanged (`factory.toml`, and any the product lists) | `changed_protected_files`, no PR |

Coverage is recorded when the product repo has `pytest-cov`.

## History
Until Dec 20, 2026 the agents ran on the OpenHands SDK with an API key. See `docs/HOW-WE-GOT-HERE.md`.

## Testing the factory itself
- **On every PR (no seat usage):** `uv run pytest -q` runs whole builds and fix rounds with scripted fake agents on a tiny temporary product repo. It checks when the factory stops, retries, builds again, opens a PR or pushes. GitHub runs it too (`.github/workflows/ci.yml`).
- **The real container:** `tests/test_docker.py` is skipped if the image isn't built. GitHub builds the image on every PR and runs it there.
- **After adding a tool or changing a stage:** do one real run with a small brief. The fake agents can't show how real agents behave.
