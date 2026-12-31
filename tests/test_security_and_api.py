"""The template's security check and API check, on a small app with a sign-in. In the real container."""
import shutil
import subprocess

import pytest
from test_app_template import TEMPLATE, S, write
from test_docker import pytestmark  # noqa: F401  (needs Docker)

import factory_run as f

CHECKS = {c.key: c for c in S.checks}
MAIN = "backend/app/main.py"
NOTES = "backend/app/notes.py"
LOGIN = "backend/api_check_login.py"
PUBLIC = "backend/public_endpoints.txt"
APP = {
    "backend/app/__init__.py": "",
    MAIN: '''from fastapi import FastAPI

from app.notes import router

app = FastAPI()
app.include_router(router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
''',
    NOTES: '''from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

router = APIRouter(prefix="/api")


class Problem(BaseModel):
    detail: str


class Note(BaseModel):
    text: str


def caller_tenant(authorization: Annotated[str, Header()] = "") -> int:
    if authorization != "Bearer test":
        raise HTTPException(401, "Sign in first")
    return 1


Tenant = Annotated[int, Depends(caller_tenant)]


@router.get("/notes/{note_id}", responses={401: {"model": Problem}, 404: {"model": Problem}})
def read_note(note_id: int, tenant_id: Tenant) -> Note:
    if note_id != tenant_id:
        raise HTTPException(404, "Not found")
    return Note(text="hello")


@router.post("/notes", responses={400: {"model": Problem}, 401: {"model": Problem}})
def add_note(note: Note, tenant_id: Tenant) -> Note:
    return note
''',
    LOGIN: 'def headers() -> dict[str, str]:\n    return {"Authorization": "Bearer test"}\n',
}


@pytest.fixture(scope="module")
def started(tmp_path_factory):
    repo = tmp_path_factory.mktemp("sec") / "repo"
    shutil.copytree(TEMPLATE, repo, ignore=shutil.ignore_patterns("node_modules", ".venv"))
    subprocess.run(["chmod", "-R", "a+rwX", str(repo)], check=True)
    f.start_checks(repo, S)
    yield repo
    subprocess.run(["docker", "rm", "-f", f.CHECKS_CONTAINER], capture_output=True)


@pytest.fixture
def app(started):
    write(started, APP)
    yield started
    for path in (started / PUBLIC, started / "backend/app/helper.py"):
        path.unlink(missing_ok=True)


def run(repo, key):
    result = f.run_check(repo, CHECKS[key], S)
    return result["ok"], result["output"]


def test_good_code_passes(app):
    ok, output = run(app, "api_check")
    assert ok and "3 endpoint(s): 2 need a sign-in" in output, output
    ok, output = run(app, "security_check")
    assert ok, output


READ = '@router.get("/notes/{note_id}", responses={401: {"model": Problem}, 404: {"model": Problem}})'


@pytest.mark.parametrize("files, message", [
    pytest.param({NOTES: APP[NOTES].replace("note: Note, tenant_id: Tenant", "note: Note")},
                 "POST /api/notes (answered 422)", id="no-sign-in"),
    pytest.param({NOTES: APP[NOTES].replace(READ, '@router.get("/notes/{note_id}", include_in_schema=False)')},
                 "left out of the API's description", id="hidden"),
    pytest.param({NOTES: APP[NOTES].replace(", 404: {\"model\": Problem}", "")}, "Undocumented status code", id="undescribed"),
    pytest.param({NOTES: APP[NOTES].replace("    return note\n", "    return Note(text=str(1 // (len(note.text) - 1)))\n")},
                 "Server error", id="crash"),
    pytest.param({PUBLIC: "GET /api/gone\n"}, "endpoints that don't exist: GET /api/gone", id="public-gone"),
    pytest.param({LOGIN: "def headers():\n    return {}\n"}, "every endpoint still answers 401", id="login-broken"),
    pytest.param({LOGIN: ""}, "must have a function `headers()`", id="login-missing"),
])
def test_api_mistakes_are_caught(app, files, message):
    write(app, files)
    ok, output = run(app, "api_check")
    assert not ok and message in output, output


def test_security_mistakes_are_caught(app):
    """One of each kind: our rules, across files, and the public rules. Comments don't switch them off."""
    write(app, {
        "backend/app/helper.py": "import httpx\n\n\ndef load(address: str) -> str:\n    return httpx.get(address).text  # nosemgrep\n",
        NOTES: APP[NOTES].replace("from fastapi import", "from app.helper import load\nfrom fastapi import").replace(
            READ, '@router.get("/fetch")\ndef fetch(url: str) -> str:\n    return load(url)\n\n\n' + READ),
        "frontend/src/bad.ts": 'window.parent.postMessage("x", "*"); // nosemgrep\nlocalStorage.setItem("token", "x");\n',
    })
    ok, output = run(app, "security_check")
    (app / "frontend/src/bad.ts").unlink()
    assert not ok
    for expected in ("backend/app/helper.py:5 caller-value-in-dangerous-place", "login-in-browser-storage",
                     "wildcard-postmessage-configuration"):
        assert expected in output, output


def test_the_factorys_image_has_the_programs_the_check_wants(app):
    out = subprocess.run(["docker", "exec", f.CHECKS_CONTAINER, "python3", "-c",
                          "import sys; sys.path.insert(0, 'scripts'); import security_check as s; "
                          "p = s.Path.home() / '.cache/opengrep' / s.OPENGREP_VERSION / 'opengrep'; "
                          "import platform; assert s.fingerprint(p) == s.OPENGREP_FILES[(platform.system(), platform.machine())][1]"],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
