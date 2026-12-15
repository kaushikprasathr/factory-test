# factory-test

Lean AI software factory (test). Turns a reviewed brief into a reviewed PR on the product repo.

## Flow
1. **Brief:** commit `briefs/NNN-name.md` to the product repo's main.
2. **Plan:** `uv run factory_run.py plan --repo ../provenant-test --brief briefs/NNN-name.md`
   - Runs in Docker with read-only planning tools (Opus). Writes `runs/<id>/PLAN.md`.
3. **Approve:** `uv run factory_run.py approve --run <id>`. The approver is your GitHub login.
4. **Build:** `uv run factory_run.py build --run <id>`
   - The coding agent runs in Docker (Sonnet). The host runs the tests, commits, pushes `factory/<id>` and opens a PR.
5. **Review and merge** the PR on GitHub after CI passes.

## Setup (each developer)
- Docker running. Pull the image: `docker pull ghcr.io/openhands/agent-server:1.68.0-python`
- `GH_CONFIG_DIR=~/.config/gh-factory gh auth login` with **your own** GitHub account.
- Put `ANTHROPIC_API_KEY=...` in `./.env` (gitignored).
- Clone the product repo next to this one, and set its push credentials to gh-factory:
  ```
  git config --local credential.https://github.com.helper ''
  git config --local --add credential.https://github.com.helper '!GH_CONFIG_DIR=$HOME/.config/gh-factory gh auth git-credential'
  ```

## Guarantees enforced by the script
- The factory and product checkouts must equal `origin/main`, so everyone runs the latest factory.
- The brief must be committed in the product repo.
- No build without an approval of that exact plan (hash check). Anyone may approve, including the person who started the run. The approver's GitHub login and ID, and whether it was a self-approval, are recorded on the run and shown in the PR.
- If main moved since planning, the build still runs from the planned commit. GitHub then requires the PR to be updated, and CI re-tests the combined code.
- The agent never gets the GitHub token. The host does all Git and GitHub work.
- Run records are in `runs/<id>/` (gitignored). They will move to Railway Postgres.

## Budget

Each agent stage has a dollar limit: planning `FACTORY_PLAN_BUDGET_USD` (default `2.00`), building `FACTORY_BUILD_BUDGET_USD` (default `1.00`). `FACTORY_BUDGET_USD` sets both. OpenHands checks between steps, so a stage can go over by one model call.
A stopped stage does not crash the factory: the run is recorded as `over_budget` (plan: not approvable; build: no PR,
unfinished work committed only to the local `factory/<run>` branch so main stays clean). Other stops are `plan_error` / `build_error`.

## Reviewing a plan

After `plan`, and again at `approve`, the factory prints a review: the plan's path and length, how many of the brief's
acceptance criteria (`AC-n`) the plan mentions (and which are missing), and a warning if planning used 80% or more of its budget.
`approve` then asks you to type `approve`; anything else leaves the run unapproved. The approval records that you confirmed
reading the plan and any criteria the plan left out.
