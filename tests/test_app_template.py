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


@app.get("/api/status")
def status() -> dict[str, str]:
    return {"status": "ready"}
''',
    "backend/public_endpoints.txt": "GET /api/status  # the brief says so\n",
    "backend/tests/test_main.py": '''import os

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.main import app


def test_health() -> None:
    assert TestClient(app).get("/health").json() == {"status": "ok"}
    assert TestClient(app).get("/api/status").status_code == 200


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
    "frontend/index.html": '''<!doctype html>
<html lang="en">
  <head><title>Test app</title></head>
  <body><div id="root"></div><script type="module" src="/src/main.tsx"></script></body>
</html>
''',
    "frontend/src/main.tsx": '''import { createRoot } from "react-dom/client";
import { Health } from "./Health";

async function load() {
  const response = await fetch("/api/status");
  return ((await response.json()) as { status: string }).status;
}

const root = document.getElementById("root");
if (root) createRoot(root).render(<Health load={load} />);
''',
    "frontend/e2e/status.spec.ts": '''import { expect, test } from "@playwright/test";

test("AC-6: the page shows the status from the API", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Status: ready")).toBeVisible();
});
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
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # secret-check looks at what git would commit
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
    assert test["tail"][2].startswith("browser: 1 passed")
    # Browser tests aren't counted: main.tsx and the page's error path have no other test.
    assert f.coverage_text(app, S) == "backend/app/ 100%, frontend/src/ 60%"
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
    pytest.param({"frontend/src/a.ts": "export const key = \"sb_secret_" + "Zk3vQ9xLr7TnB2mWc8Yd4\";\n"}, "secret_check",
                 "supabase-secret-key", id="leaked-secret"),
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
        every_runner = ["frontend/tests/Health.test.tsx", "backend/tests/test_main.py", "frontend/e2e/status.spec.ts"]
        assert f.collected_cases(app, every_runner, S) == 6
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


SPEC = 'import { expect, test } from "@playwright/test";\n\n'


def test_only_the_browser_test_sees_that_page_and_api_do_not_fit(app, tmp_path):
    main = app / "backend/app/main.py"
    before = main.read_text()
    main.write_text(before.replace('{"status": "ready"}', '{"state": "ready"}'))
    try:
        test = f.run_tests(app, S)
        assert test["exit_code"] != 0
        assert [line.split(",")[0] for line in test["tail"]][1:] == ["frontend: Tests 3 passed (3)", "browser: 1 failed"]
        assert test["tail"][0].startswith("backend: 2 passed")
        result = f.run_new_tests(app, tmp_path, "before", ["frontend/e2e/status.spec.ts"], S)
        assert result == {"outcomes": {"status.spec.ts: AC-6: the page shows the status from the API": "failed"}, "not_loaded": []}
    finally:
        main.write_text(before)


def test_an_app_that_does_not_start_is_not_a_failed_browser_test(app, tmp_path):
    main = app / "backend/app/main.py"
    before = main.read_text()
    main.write_text("import missing_package\n")
    try:
        result = f.run_new_tests(app, tmp_path, "before", ["frontend/e2e/status.spec.ts"], S)
        assert result == {"outcomes": {}, "not_loaded": ["frontend/e2e/status.spec.ts"]}
    finally:
        main.write_text(before)


def test_browser_tests_that_prove_nothing_are_refused(app):
    path = app / "frontend/e2e/bad.spec.ts"
    path.write_text(SPEC + 'test("a", async ({ page }) => {\n  await page.goto("/");\n  await page.waitForTimeout(9);\n});\n\n'
                    'test("b", async ({ page }) => {\n  expect(page.getByText("x")).toBeVisible();\n  await page.goto("/");\n});\n')
    try:
        output = f.failed_test_file_checks(app, ["frontend/e2e/bad.spec.ts"], S)["frontend_code_check"]["output"]
        for rule in ("expect-expect", "no-wait-for-timeout", "missing-playwright-await"):
            assert f"playwright/{rule}" in output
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
    assert S.is_protected(".github/osv-scanner.toml") and S.is_protected(".github/workflows/package_audit.yml")
    deny = f.stage_tools("build", S)["deny"]
    for name in ("factory.toml", "backend/ruff.toml", "backend/mypy.ini", "frontend/eslint.config.js", "frontend/tsconfig.json",
                 "frontend/vitest.config.ts", "frontend/vitest.setup.ts", "frontend/playwright.config.ts"):
        assert (TEMPLATE / name).is_file()
        assert f"Edit({name})" in deny
    # package.json holds scripts an agent may change, so no check may go through them.
    assert not [str(c.command) for c in S.checks if c.command.words[0] in ("npm", "npx")]


def test_an_agents_container_gets_the_packages(app):
    name = f"{f.CHECKS_CONTAINER}-agent"
    out = subprocess.run(["docker", "run", "--rm", "--init", "-i", "--name", name, *f.agent_options(name, S),
                          "-v", f"{app}:{f.REPO_IN_CONTAINER}", f.IMAGE, "sh", "-c",
                          "cat; node frontend/node_modules/typescript/bin/tsc -p frontend && echo types ok"],
                         input="the message\n", capture_output=True, text=True)
    assert out.stdout == "the message\ntypes ok\n", out.stderr


def run_checks():
    return subprocess.run(["docker", "exec", f.CHECKS_CONTAINER, "python3", "scripts/run_checks.py"], capture_output=True, text=True)


def test_what_github_runs(app):
    """scripts/run_checks.py runs everything in factory.toml, goes on after a failure, and names what failed."""
    good = run_checks()
    assert good.returncode == 0, good.stdout[-3000:] + good.stderr[-2000:]
    assert good.stdout.count("passed: ") == len(S.checks) + len(S.suites)
    write(app, {"backend/app/bad.py": "import os\n", "frontend/src/bad.ts": 'export const n: number = "x";\n'})
    bad = run_checks()
    assert bad.returncode == 1
    assert "::error::Failed: Backend code (Ruff), Frontend types (TypeScript)\n" in bad.stdout
    assert "passed: Tests: browser" in bad.stdout


def test_github_checks_a_repo_without_an_app(app):
    for folder in ("backend/app", "frontend/src"):
        (app / folder).rename(app / f"{folder}-away")
    try:
        out = run_checks()
    finally:
        for folder in ("backend/app", "frontend/src"):
            (app / f"{folder}-away").rename(app / folder)
    assert out.returncode == 0 and "no app code yet" in out.stdout and out.stdout.count("passed: ") == 1, out.stdout
