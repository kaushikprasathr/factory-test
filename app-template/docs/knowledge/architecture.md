# How the app is put together

Nothing is built yet. The first brief creates the base, and its builder describes it here: the main files, how a request
finds the caller's tenant and role, and how a screen gets its data.

Fixed names, which the checks rely on:
- `backend/app/main.py` has the FastAPI app, named `app`. `GET /health` answers 200.
- `backend/alembic.ini` and `backend/alembic/`: the database changes. `env.py` reads the address from `DATABASE_URL`, and sets
  `target_metadata` to the models and `compare_server_default=True`.
- `frontend/index.html` and `frontend/src/`: the pages. `frontend/tests/`: their tests. `frontend/e2e/`: tests in a real browser.
