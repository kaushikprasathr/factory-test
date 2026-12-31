# App template

Settings and checks for a new app that the factory will build. **There is no app code here:** the first brief makes the agents create it.

To start an app, copy everything in this folder, hidden files included, into the empty app repo and replace this README.

| File | What it is |
|---|---|
| `factory.toml` | Tells the factory where the tests are and which checks to run |
| `.github/workflows/package_audit.yml` | Looks every day for packages with known security holes (OSV-Scanner) |
| `.github/osv-scanner.toml` | Holes we accept until a date, because there is no fix yet |
| `.github/secret-check-accepted` | Optional. Fingerprints of findings that a founder has accepted as not secret |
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
- **The settings of the checks are protected:** an agent can't change them. A founder changes them in a normal pull request.

Not here yet: security rules, the GitHub checks that run the tests, and the rules for agents (`AGENTS.md`).
