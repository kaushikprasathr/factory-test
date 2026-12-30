"""The app template in the real container: its checks pass on good code and catch planted mistakes.

Needs the agents' image, like test_docker.py.
"""
import shutil
import subprocess
from pathlib import Path

import pytest
from test_docker import pytestmark  # noqa: F401  (skips these tests too if the image isn't built)

import factory_run as f
import product_settings as ps

TEMPLATE = Path(f.HERE) / "app-template"
S = ps.parse((TEMPLATE / "factory.toml").read_text())

GOOD = {
    "backend/app/__init__.py": "",
    "backend/app/main.py": '''from fastapi import FastAPI

app = FastAPI()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
''',
    "backend/tests/test_main.py": '''import os

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.main import app


def test_health() -> None:
    assert TestClient(app).get("/health").json() == {"status": "ok"}


def test_database() -> None:
    with create_engine(os.environ["DATABASE_URL"]).connect() as connection:
        assert connection.execute(text("SELECT 1")).scalar() == 1
''',
    "frontend/src/Health.tsx": '''import { useEffect, useState } from "react";

export function Health({ load }: { load: () => Promise<string> }) {
  const [status, setStatus] = useState("");
  useEffect(() => {
    let current = true;
    load()
      .then((found) => {
        if (current) setStatus(found);
      })
      .catch(() => {
        if (current) setStatus("unknown");
      });
    return () => {
      current = false;
    };
  }, [load]);
  return <p>Status: {status}</p>;
}
''',
}
AWAIT = "export async function a(save: () => Promise<void>) {\n  save();\n  await Promise.resolve();\n}\n"


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    repo = tmp_path_factory.mktemp("app") / "repo"
    shutil.copytree(TEMPLATE, repo, ignore=shutil.ignore_patterns("node_modules", ".venv"))
    write(repo, GOOD)
    # On Linux the container's user may have another ID than this one.
    subprocess.run(["chmod", "-R", "a+rwX", str(repo)], check=True)
    f.start_checks(repo, S)
    yield repo
    subprocess.run(["docker", "rm", "-f", f.CHECKS_CONTAINER], capture_output=True)


def write(repo, files):
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)


def failed_checks(repo):
    return {k: c["output"] for k, c in f.run_checks(repo, S).items() if not c["ok"]}


def test_good_code_passes(app):
    test = f.run_tests(app, S)
    assert test["exit_code"] == 0, test["output"]
    assert failed_checks(app) == {}


@pytest.mark.parametrize("files, check, message", [
    pytest.param({"frontend/src/a.ts": 'export const n: number = "x";\n'}, "frontend_type_check", "TS2322", id="wrong-type"),
    pytest.param({"frontend/src/a.ts": AWAIT}, "frontend_code_check", "no-floating-promises", id="forgotten-await"),
    pytest.param({"frontend/src/a.tsx": "export function A({ n }: { n: string[] }) {\n  return (\n    <ul>\n"
                  "      {n.map((x, i) => (\n        <li key={i}>{x}</li>\n      ))}\n    </ul>\n  );\n}\n"},
                 "frontend_code_check", "no-array-index-key", id="warnings-count"),
    pytest.param({"frontend/src/a.ts": "/* eslint-disable */\n" + AWAIT}, "frontend_code_check", "no-floating-promises",
                 id="disable-comment-has-no-effect"),
    pytest.param({"frontend/src/a.config.ts": AWAIT}, "frontend_code_check", "no-floating-promises",
                 id="file-name-does-not-skip-the-check"),
    pytest.param({"frontend/src/a.ts": '// @ts-nocheck\nexport const n: number = "x";\n'}, "frontend_code_check",
                 "ban-ts-comment", id="type-check-cannot-be-switched-off"),
    pytest.param({"frontend/src/a.ts": AWAIT, "frontend/src/eslint.config.js": "export default [];\n"},
                 "frontend_code_check", "no-floating-promises", id="second-eslint-settings-have-no-effect"),
    pytest.param({"backend/app/a.py": "import os\n", "backend/app/ruff.toml": 'lint.select = ["E9"]\n'},
                 "code_check", "F401", id="second-ruff-settings-have-no-effect"),
    pytest.param({"backend/app/a.py": "def a() -> str:\n    return 1\n"}, "type_check", "return-value", id="wrong-python-type"),
])
def test_planted_mistakes_are_caught(app, files, check, message):
    write(app, files)
    try:
        assert message in failed_checks(app).get(check, "passed")
    finally:
        for path in files:
            (app / path).unlink()


def test_package_files_that_do_not_match_are_reported(app):
    package = app / "frontend" / "package.json"
    before = package.read_text()
    package.write_text(before.replace('"react": "^19.3.1"', '"react": "^18.0.0"'))
    try:
        assert "`npm --prefix frontend ci --prefer-offline` failed" in failed_checks(app)["frontend_type_check"]
    finally:
        package.write_text(before)
    assert failed_checks(app) == {}


def test_agents_cannot_change_the_settings_of_the_checks():
    deny = f.stage_tools("build", S)["deny"]
    for name in ("factory.toml", "backend/ruff.toml", "backend/mypy.ini", "frontend/eslint.config.js", "frontend/tsconfig.json"):
        assert (TEMPLATE / name).is_file()
        assert f"Edit({name})" in deny
    # package.json holds scripts an agent may change, so no check may go through them.
    assert not [str(c.command) for c in S.checks if c.command.words[0] in ("npm", "npx")]


def test_an_agents_container_gets_the_packages(app):
    name = f"{f.CHECKS_CONTAINER}-agent"
    out = subprocess.run(["docker", "run", "--rm", "-i", "--name", name, *f.agent_options(name, S),
                          "-v", f"{app}:{f.REPO_IN_CONTAINER}", f.IMAGE, "sh", "-c",
                          "cat; node frontend/node_modules/typescript/bin/tsc -p frontend && echo types ok"],
                         input="the message\n", capture_output=True, text=True)
    assert out.stdout == "the message\ntypes ok\n", out.stderr
