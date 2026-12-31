"""Checks the running API against its own description. Run it from backend/.

1. Sign-in: every endpoint must answer 401 to a caller who isn't signed in, unless backend/public_endpoints.txt names it.
2. Schemathesis sends about 50 generated requests to each endpoint. It finds crashes, and replies that the API's
   description doesn't mention. If there are endpoints with a sign-in, backend/api_check_login.py must have a function
   `headers() -> dict[str, str]` that creates a user in the test database and returns the headers of a signed-in request.

It doesn't know what the app should do, or whose data is whose: those need tests.
Exit code 0: all good. 1: a problem in the app. 2: the check could not run.
"""
import importlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PUBLIC = Path("public_endpoints.txt")
METHODS = ("get", "post", "put", "patch", "delete")


def stop(code: int, message: str) -> None:
    print(message)
    sys.exit(code)


def main() -> None:
    if not Path("app/main.py").is_file():
        stop(0, "No app/main.py, so there is no API to check.")
    if "localhost" not in os.environ.get("DATABASE_URL", "localhost"):
        stop(2, "DATABASE_URL must be the local test database, because this check writes to it.")
    if Path("alembic.ini").is_file():
        done = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], capture_output=True, text=True)
        if done.returncode:
            stop(1, f"The database changes can't be applied:\n{done.stderr[-2000:]}")
    sys.path.insert(0, str(Path.cwd()))
    try:
        from fastapi.routing import iter_route_contexts
        from fastapi.testclient import TestClient

        app = importlib.import_module("app.main").app
        description = app.openapi()
    except Exception as e:  # noqa: BLE001  (any mistake in the app)
        stop(1, f"The app can't be loaded: {type(e).__name__}: {e}")
    client = TestClient(app, raise_server_exceptions=False, follow_redirects=False)

    endpoints = {f"{method.upper()} {path}" for path, item in description["paths"].items() for method in item if method in METHODS}
    lines = PUBLIC.read_text().splitlines() if PUBLIC.is_file() else []
    public = {line.split("#")[0].strip() for line in lines} - {""} | {"GET /health"}
    if unknown := sorted(public - endpoints - {"GET /health"}):
        stop(1, f"{PUBLIC} names endpoints that don't exist: {', '.join(unknown)}")
    # FastAPI's own function, because app.routes doesn't show the routes of included routers.
    hidden = sorted({r.path for r in iter_route_contexts(app.routes) if getattr(r, "include_in_schema", True) is False} - {
        app.openapi_url, app.docs_url, app.redoc_url, app.swagger_ui_oauth2_redirect_url})
    if hidden:
        stop(1, f"These addresses are left out of the API's description, so nothing checks them: {', '.join(hidden)}")

    def ask(endpoint: str, headers: dict[str, str] | None = None) -> int:
        method, path = endpoint.split(" ", 1)
        return client.request(method, re.sub(r"\{[^}]*\}", "1", path), headers=headers).status_code

    closed = sorted(endpoints - public)
    if open_ones := [f"{e} (answered {status})" for e in closed if (status := ask(e)) != 401]:
        stop(1, "These endpoints don't answer 401 to a caller who isn't signed in:\n  " + "\n  ".join(open_ones)
                + f"\nCheck the sign-in first. Only if the brief says an endpoint is public, add it to backend/{PUBLIC}.")

    options = []
    if closed:
        try:
            headers = importlib.import_module("api_check_login").headers()
        except Exception as e:  # noqa: BLE001
            stop(1, "backend/api_check_login.py must have a function `headers()` that creates a user and returns the headers of a "
                    f"signed-in request. It failed: {type(e).__name__}: {e}")
        if all(ask(e, headers) == 401 for e in closed):
            stop(1, "With the headers from backend/api_check_login.py, every endpoint still answers 401.")
        options = [part for name, value in headers.items() for part in ("-H", f"{name}: {value}")]

    # An empty settings file of our own: a schemathesis.toml in the repo can't switch checks off.
    with tempfile.NamedTemporaryFile(suffix=".toml") as config:
        # The fixed seed makes a failure repeatable.
        done = subprocess.run([sys.executable, "-m", "schemathesis.cli", "--config-file", config.name, "run", app.openapi_url,
                               "--app", "app.main:app", "--max-examples", "50", "--seed", "1", "--no-color", *options],
                              capture_output=True, text=True)
    if done.returncode:
        stop(1, (done.stdout + done.stderr)[-5000:])
    print(f"{len(endpoints)} endpoint(s): {len(closed)} need a sign-in, and all replies match the description.")


if __name__ == "__main__":
    main()
