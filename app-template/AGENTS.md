# Rules for agents

Read this first on every run. Only a founder changes this file, in a pull request of its own.

## Read before you plan
- `docs/knowledge/`: how the app is put together.
- `docs/decisions/`: what the founders decided. Follow it, don't reopen it.
- `docs/features/`: what earlier briefs built. New work extends it.
- The brief for this run, in `briefs/`.

## The app
- `backend/`: Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Pydantic 2, PostgreSQL 16.
- `frontend/`: React, TypeScript, Vite.
- API addresses start with `/api`. Only `GET /health` doesn't.
- A new library or service needs a decision in `docs/decisions/` that a founder agreed to. The brief must name it.

## Scope
- Build what the brief asks for, nothing more. List assumptions, don't guess silently.
- Don't commit, push, or change CI, the checks or their settings. The factory does Git.
- When a feature is done, write or update `docs/features/<brief file name>.md`: what it does, its files, tests and
  assumptions. If it changes how the app is put together, update `docs/knowledge/architecture.md` too.

## Tenants (customers)
A tenant is one customer organisation. One tenant must never see or change another tenant's data.
- Every table has a required `tenant_id` with a foreign key to the tenants table, written in the class itself. Only the tenants table itself, and
  tables a decision in `docs/decisions/` names as shared, don't.
- Every query on such a table filters by the caller's tenant, in reads, updates and deletes alike.
- The tenant comes from the signed-in caller. Never take it from the address, the body or a header the caller can choose.
- Unique rules include `tenant_id`, and a reference between two tables may not cross tenants.
- Another tenant's record answers 404, the same as one that doesn't exist. A 403 would reveal that it exists.

## Roles
- Every endpoint checks that the caller is signed in and has a role that allows the action. The check runs in the
  backend; hiding a button is not a check. Not signed in: 401. Wrong role: 403.
- Only endpoints that a brief calls public are open. `GET /health` is one, and it returns no data. Name each other one in
  `backend/public_endpoints.txt`, one per line, such as `POST /api/sign-in`. The API check wants a 401 from all the rest.
- With the first sign-in, write `backend/api_check_login.py`: a function `headers() -> dict[str, str]` that creates a tenant
  and a user in the test database and returns the headers of a signed-in request. The API check uses it.

## Data and secrets
- Settings and secrets come from environment variables (`pydantic-settings`). Never write one in the code.
- Never log or return secrets, personal data or a raw error from the database.
- The API's description names every status code an endpoint can return, errors included. FastAPI itself answers 400 to a body
  that isn't JSON, so an endpoint with a body describes that too.
- Send values to the database as parameters. Never put them into SQL text.

## Database changes
- Every change to a table is a new Alembic change with an undo that brings back the old structure exactly.
- Never edit a change that is on main. Write a new one.
- Make a change that also works on a table with rows. If it deletes data, say so in the plan.
- A rule written as a database `CHECK` needs its own test: the automatic check doesn't compare those.

## Tests
- Tests come first. The factory's tester writes them from the brief, and the builder makes them pass. The builder never
  changes a test.
- Every acceptance criterion `AC-n` has a test with its number in the name.
- An endpoint that needs a sign-in has tests for: the normal case, invalid input, not signed in, a role that may not do it,
  and **another tenant's record** (404, and the record is unchanged afterwards). A list shows only the caller's tenant.
- Tests of a feature are in files of their own, so two features built at the same time don't clash:
  `backend/tests/test_<brief file name>.py` (dashes become underscores), `frontend/tests/`, `frontend/e2e/`.
- Every screen shows something sensible while it loads, when there is nothing to show, and when the API fails.

## One area, one file
Two founders may build different briefs at the same time. Put a new area (its endpoints, tables and screens) in files of its
own, and touch shared files as little as possible. If a brief needs a shared file changed, say so in the plan.
