# App template

Settings and checks for a new app that the factory will build. **There is no app code here:** the first brief makes the agents create it.

To start an app, copy everything in this folder, hidden files included, into the empty app repo and replace this README.

| File | What it is |
|---|---|
| `factory.toml` | Tells the factory where the tests are and which checks to run |
| `AGENTS.md` | The rules every agent reads first: scope, tenants, roles, secrets, database changes and tests |
| `briefs/TEMPLATE.md` | The form for a brief |
| `.claude/skills/new-brief/` | `/new-brief` in Claude Code: interviews you, writes the brief and opens its pull request |
| `docs/` | How the app is put together, the founders' decisions, and one page per built feature |
| `.github/workflows/ci.yml` | Runs every check and test on each pull request |
| `.github/secret-check/` | The factory's secret check, for `ci.yml` |
| `scripts/check_briefs.py` | Checks that a brief is complete |
| `scripts/run_checks.py` | Runs everything in `factory.toml`, for `ci.yml` |
| `.github/workflows/package_audit.yml` | Looks every day for packages with known security holes (OSV-Scanner) |
| `.github/osv-scanner.toml` | Holes we accept until a date, because there is no fix yet |
| `.github/secret-check-accepted` | Optional. Fingerprints of findings that a founder has accepted as not secret |
| `.github/workflows/code_review.yml` | An AI reviewer that comments on each pull request. Write `/code-review` in a comment to run it again |
| `security/` | Our own security rules, each with good and bad examples |
| `scripts/security_check.py` | Runs our rules (Opengrep) and the public ones (Semgrep) |
| `scripts/api_check.py` | Checks that endpoints need a sign-in, and that replies match the API's description (Schemathesis) |
| `scripts/db_check.py` | Applies, undoes and applies again every database change on a real PostgreSQL |
| `backend/` | Python packages, and the settings for Ruff and mypy |
| `frontend/` | React packages, and the settings for TypeScript, ESLint, Vite, Vitest and Playwright |

Good to know:
- **The first brief must create both parts:** a small backend, and a first page in `frontend/src`, each with a test. The checks fail while either is empty.
- **TypeScript stays on 6.0** until typescript-eslint supports 7.
- **The `overrides` entry in `package.json`** is there because eslint-plugin-jsx-a11y doesn't list ESLint 10 yet. Remove it when it does.
- **The browser tests start the app themselves,** so it must keep to a few names: `app` in `backend/app/main.py`, a `GET /health` that answers 200, and API addresses that start with `/api`. If there is a `backend/alembic.ini`, the database changes run first.
- **`@playwright/test` has a fixed version** that matches the browser in the factory's Docker image. Change both together.
- **The database check reads `backend/alembic.ini`.** In `alembic/env.py`, set `target_metadata` to the models and `compare_server_default=True`, and read the address from `DATABASE_URL`. A database rule written as a `CHECK` needs its own test, because Alembic doesn't compare those.
- **Types in test files aren't checked,** because tests are written before the code they use exists.
- **Until there is app code,** `ci.yml` checks only the briefs and looks for leaked secrets.
- **The settings of the checks are protected:** an agent can't change them. A founder changes them in a normal pull request.
- **The AI review needs a token** in the repo's Actions secrets: `CLAUDE_CODE_OAUTH_TOKEN`, from `claude setup-token`. It is advice, so don't make it a required check.
- **A table that all tenants share** needs a decision in `docs/decisions/`, and a founder adds its name to the rule `table-without-tenant`.

