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
    "frontend/tests/Health.test.tsx": '''import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { Health } from "../src/Health";

test("AC-1: shows the status", async () => {
  render(<Health load={() => Promise.resolve("ok")} />);
  expect(await screen.findByText("Status: ok")).toBeInTheDocument();
});

test.each(["a", "b"])("AC-2: shows %s", async (status) => {
  render(<Health load={() => Promise.resolve(status)} />);
  expect(await screen.findByText(`Status: ${status}`)).toBeVisible();
});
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
    assert test["tail"][0].startswith("backend: 2 passed") and test["tail"][1] == "frontend: Tests 3 passed (3)"
    # The page's error path has no test.
    assert f.coverage_text(app, S) == "backend/app/ 100%, frontend/src/ 90%"
    assert not (app / "frontend/coverage").exists()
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


def vitest_file(body):
    return 'import { expect, test } from "vitest";\n' + body


def test_tests_written_before_the_code(app, tmp_path):
    """What the factory records when the tester has finished and the builder hasn't started."""
    files = {
        "frontend/tests/New.test.tsx": 'import { render } from "@testing-library/react";\n' + vitest_file(
            'import { New } from "../src/New";\n\ntest("AC-3: not there yet", () => {\n  render(<New />);\n'
            '  expect(document.body).toHaveTextContent("new");\n});\n'),
        "frontend/tests/mixed.test.ts": vitest_file(
            'import * as health from "../src/Health";\n\ntest("AC-4: new function", () => {\n'
            '  expect(health).toHaveProperty("extra");\n});\ntest("AC-5: already true", () => {\n'
            '  expect(health).toHaveProperty("Health");\n});\n'),
    }
    write(app, files)
    try:
        # The tester can't fix a finding that is only there because the code is missing.
        assert f.failed_test_file_checks(app, list(files), S) == {}
        result = f.run_new_tests(app, tmp_path, "before", list(files), S)
        assert result == {"not_loaded": ["frontend/tests/New.test.tsx"],
                          "outcomes": {"mixed.test.ts: AC-4: new function": "failed", "mixed.test.ts: AC-5: already true": "passed"}}
        assert f.collected_cases(app, ["frontend/tests/Health.test.tsx", "backend/tests/test_main.py"], S) == 5
    finally:
        for path in files:
            (app / path).unlink()


@pytest.mark.parametrize("body, message", [
    pytest.param('test("a", () => {\n  const x = 1;\n  void x;\n});\n', "expected any number of assertion", id="checks-nothing"),
    pytest.param('test.only("a", () => {\n  expect(1).toBe(1);\n});\n', "Unexpected .only", id="hides-other-tests"),
    pytest.param('test("a", () => {\n  expect({ a: 1 }).toMatchSnapshot();\n});\n', "mismatched", id="new-snapshot"),
    pytest.param('test("a", () => {\n  void Promise.reject(new Error("lost"));\n  expect(1).toBe(1);\n});\n', "lost",
                 id="lost-error"),
])
def test_vitest_tests_that_prove_nothing_fail(app, body, message):
    path = app / "frontend/tests/bad.test.ts"
    path.write_text(vitest_file(body))
    try:
        test = f.run_tests(app, S)
        assert test["exit_code"] != 0 and message in test["output"]
        assert not (app / "frontend/tests/__snapshots__").exists()
    finally:
        path.unlink()


def test_the_tester_must_fix_its_own_files(app):
    path = app / "frontend/tests/bad.test.ts"
    path.write_text(vitest_file('test("a", () => {\n  const left = 1;\n  expect(1).toBe(1);\n});\n'))
    try:
        assert "no-unused-vars" in f.failed_test_file_checks(app, ["frontend/tests/bad.test.ts"], S)["frontend_code_check"]["output"]
    finally:
        path.unlink()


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
    for name in ("factory.toml", "backend/ruff.toml", "backend/mypy.ini", "frontend/eslint.config.js", "frontend/tsconfig.json",
                 "frontend/vitest.config.ts", "frontend/vitest.setup.ts"):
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
