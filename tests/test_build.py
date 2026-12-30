"""Whole `build` runs with fake agents: when does the factory stop, retry, build again or open a PR?"""
import argparse
import hashlib
import types

import pytest
from conftest import LIMIT

import factory_run as f

TEST = "tests/test_extra.py"
CODE = "app/extra.py"
GOOD_TEST = {TEST: "def test_ac1_x():\n    from app import extra\n\n    assert extra.VALUE == 1\n"}
LINT_TEST = {TEST: "import os\n\n\n" + GOOD_TEST[TEST]}
GOOD = {CODE: "VALUE = 1\n"}
LINT = {CODE: "import os\n\nVALUE = 1\n"}
BAD_TYPE = {CODE: 'VALUE = 1\n\n\ndef label() -> str:\n    return VALUE\n'}  # tests and ruff pass
WRONG = {CODE: "VALUE = 2\n"}
CHEAT = {CODE: "VALUE = 2\n", TEST: "def test_ac1_x():\n    assert True\n"}


@pytest.fixture
def run(product, agents, monkeypatch):
    prs = []
    monkeypatch.setattr(f, "open_pr", lambda repo, rec, plan, settings: (prs.append(rec["branch"]), rec.update(status="pr_open")))
    run_dir = f.RUNS / "r1"
    run_dir.mkdir(parents=True)
    (run_dir / "PLAN.md").write_text("plan")
    f.save_record(run_dir, {
        "run_id": "r1", "status": "approved", "repo": str(product), "brief": "b.md", "brief_text": "**AC-1** x",
        "start_commit": f.git(product, "rev-parse", "HEAD"),
        "approval": {"by": "tester", "at": "now", "plan_sha256": hashlib.sha256(b"plan").hexdigest()}})

    def build(test=(), code=()):
        agents.script = {"test": list(test), "build": list(code)}
        agents.calls.clear()
        f.cmd_build(argparse.Namespace(run="r1"))
        assert f.git(product, "status", "--porcelain") == ""  # the product folder is always left clean
        assert f.git(product, "branch", "--show-current") == "main"
        return f.load_record(run_dir)

    return types.SimpleNamespace(build=build, prs=prs, agents=agents, repo=product, dir=run_dir)


@pytest.mark.parametrize("test, code, status, calls", [
    pytest.param([GOOD_TEST], [GOOD], "pr_open", ["test", "build"], id="clean"),
    pytest.param([LINT_TEST, GOOD_TEST], [GOOD], "pr_open", ["test", "test", "build"], id="tester-fixes-ruff"),
    pytest.param([GOOD_TEST], [LINT, GOOD], "pr_open", ["test", "build", "build"], id="builder-fixes-ruff"),
    pytest.param([GOOD_TEST], [WRONG, GOOD], "pr_open", ["test", "build", "build"], id="builder-fixes-tests"),
    pytest.param([LINT_TEST, LINT_TEST], [], "tester_code_check_failed", ["test", "test"], id="tester-fails-twice"),
    pytest.param([GOOD_TEST], [WRONG, WRONG], "build_failed", ["test", "build", "build"], id="tests-fail-twice"),
    pytest.param([GOOD_TEST], [LINT, LINT], "code_check_failed", ["test", "build", "build"], id="ruff-fails-twice"),
    pytest.param([GOOD_TEST], [BAD_TYPE, GOOD], "pr_open", ["test", "build", "build"], id="builder-fixes-types"),
    pytest.param([GOOD_TEST], [BAD_TYPE, BAD_TYPE], "type_check_failed", ["test", "build", "build"], id="types-fail-twice"),
    pytest.param([GOOD_TEST], [CHEAT], "builder_changed_tests", ["test", "build"], id="cheats-no-retry"),
    pytest.param([GOOD_TEST], [WRONG, CHEAT], "builder_changed_tests", ["test", "build", "build"], id="cheats-on-retry"),
    pytest.param([GOOD_TEST], [LIMIT], "seat_limit", ["test", "build"], id="seat-limit-no-retry"),
    pytest.param([{**GOOD_TEST, **GOOD}], [], "tester_out_of_scope", ["test"], id="tester-writes-code"),
])
def test_build(run, capsys, test, code, status, calls):
    rec = run.build(test, code)
    assert (rec["status"], run.agents.calls) == (status, calls)
    assert run.prs == (["factory/r1"] if status == "pr_open" else [])
    assert ("build --run r1" in capsys.readouterr().out) == (status != "pr_open")


# A stand-in for the product's security check: "eval" is a finding, "OFFLINE" means the check can't run.
SECURITY = """import sys
from pathlib import Path

code = "".join(p.read_text() for p in Path("app").glob("*.py"))
print("security check ran")
sys.exit(2 if "OFFLINE" in code else 1 if "eval(" in code else 0)
"""
UNSAFE = {CODE: 'VALUE: int = eval("1")\n'}
OFFLINE = {CODE: 'VALUE = 1\nNOTE = "OFFLINE"\n'}


@pytest.mark.parametrize("code, status, calls, result", [
    ([GOOD], "pr_open", ["test", "build"], "passed"),
    ([UNSAFE, GOOD], "pr_open", ["test", "build", "build"], "passed"),
    ([UNSAFE, UNSAFE], "security_check_failed", ["test", "build", "build"], "failed"),
    ([OFFLINE], "security_check_failed", ["test", "build"], "could not run"),
], ids=["clean", "fixed-on-retry", "fails-twice", "cannot-run-no-retry"])
def test_security_check(run, code, status, calls, result):
    (run.repo / "scripts").mkdir()
    (run.repo / "scripts" / "security_check.py").write_text(SECURITY)
    f.git(run.repo, "add", "-A")
    f.git(run.repo, "commit", "-qm", "security check")
    f.save_record(run.dir, {**f.load_record(run.dir), "start_commit": f.git(run.repo, "rev-parse", "HEAD")})
    rec = run.build([GOOD_TEST], code)
    assert (rec["status"], run.agents.calls) == (status, calls)
    assert f.check_text(rec["security_check"]) == result
    assert run.prs == (["factory/r1"] if status == "pr_open" else [])


def test_retry_message_holds_the_exact_problem(run):
    run.build([GOOD_TEST], [LINT, GOOD])
    first, second = run.agents.messages[-2:]
    assert second.startswith(first)
    assert "app/extra.py:1:8: F401" in second


def test_every_agent_is_told_the_command_rules(run):
    run.build([GOOD_TEST], [LINT, GOOD])
    assert run.agents.calls == ["test", "build", "build"]
    assert all(f.COMMAND_STYLE in m for m in run.agents.messages)


def test_retry_usage_is_added_up(run):
    rec = run.build([GOOD_TEST], [WRONG, GOOD])
    assert rec["build_stage"]["cost_usd"] == 0.2
    assert rec["test_stage"]["cost_usd"] == 0.1


@pytest.mark.parametrize("first_code, first_status", [([WRONG, WRONG], "build_failed"), ([LIMIT], "seat_limit")])
def test_build_again_on_the_same_plan(run, first_code, first_status):
    assert run.build([GOOD_TEST], first_code)["status"] == first_status
    rec = run.build([GOOD_TEST], [GOOD])
    assert rec["status"] == "pr_open"
    assert run.prs == ["factory/r1-2"]
    assert [(a["status"], a["branch"]) for a in rec["attempts"]] == [(first_status, "factory/r1")]
    assert f.git(run.repo, "branch", "--list", "factory/r1")  # the old attempt is kept
    with pytest.raises(SystemExit, match="this run is 'pr_open'"):
        run.build()


def test_changed_plan_is_refused(run):
    (run.dir / "PLAN.md").write_text("another plan")
    with pytest.raises(SystemExit, match="PLAN.md changed after approval"):
        run.build()


def test_product_without_ruff_and_mypy_builds_as_before(run):
    config = run.repo / "pyproject.toml"
    config.write_text(config.read_text().split("[tool.ruff")[0])
    f.git(run.repo, "commit", "-qam", "no ruff, no mypy")
    rec = f.load_record(run.dir)
    f.save_record(run.dir, {**rec, "start_commit": f.git(run.repo, "rev-parse", "HEAD")})
    rec = run.build([LINT_TEST], [{CODE: "import os\n\n" + BAD_TYPE[CODE]}])
    assert rec["status"] == "pr_open"
    assert not [k for k in rec if k.endswith("_check")]


def test_test_data_files_are_committed_with_the_tests(run):
    rec = run.build([{**GOOD_TEST, "tests/data/x.json": "{}\n"}], [GOOD])
    assert rec["status"] == "pr_open"
    assert "tests/data/x.json" in f.git(run.repo, "show", "--name-only", "--format=", rec["tests"]["commit"])


# ------------------------------------------------------------ a product repo with its own factory.toml

FACTORY_TOML = """
tests = ["backend/tests/**"]
protected = [".github/**"]
builder_commands = ["uv run"]

[[suites]]
name = "backend"
runner = "pytest"
command = "uv run --directory backend pytest -q"
folder = "backend"

[[checks]]
key = "code_check"
label = "Code check (ruff)"
command = "uv run --directory backend ruff check"
folder = "backend"
on_test_files = true

[[checks]]
key = "docs_check"
label = "Docs check"
command = "uv run --directory backend python check_docs.py"
cannot_run = [2]
"""
B_TEST = {"backend/" + TEST: GOOD_TEST[TEST]}
B_LINT_TEST = {"backend/" + TEST: LINT_TEST[TEST]}
B_GOOD = {"backend/" + CODE: GOOD[CODE], "docs/extra.md": "x\n"}
B_WRONG = {**B_GOOD, "backend/" + CODE: WRONG[CODE]}
B_NO_DOCS = {"backend/" + CODE: GOOD[CODE]}


@pytest.fixture
def backend_run(run):
    """The tiny product moved into backend/, described by a factory.toml."""
    (run.repo / "backend").mkdir()
    for name in ("app", "tests", "pyproject.toml", "uv.lock"):
        f.git(run.repo, "mv", name, f"backend/{name}")
    (run.repo / "factory.toml").write_text(FACTORY_TOML)
    (run.repo / "backend" / "check_docs.py").write_text(
        "import sys\nfrom pathlib import Path\n\nsys.exit(0 if Path('../docs/extra.md').exists() else 1)\n")
    f.git(run.repo, "add", "-A")
    f.git(run.repo, "commit", "-qm", "backend folder")
    f.save_record(run.dir, {**f.load_record(run.dir), "start_commit": f.git(run.repo, "rev-parse", "HEAD")})
    return run


@pytest.mark.parametrize("test, code, status, calls", [
    pytest.param([B_TEST], [B_GOOD], "pr_open", ["test", "build"], id="clean"),
    pytest.param([B_LINT_TEST, B_TEST], [B_GOOD], "pr_open", ["test", "test", "build"], id="tester-fixes-ruff"),
    pytest.param([B_TEST], [B_WRONG, B_GOOD], "pr_open", ["test", "build", "build"], id="builder-fixes-tests"),
    pytest.param([B_TEST], [B_NO_DOCS, B_NO_DOCS], "docs_check_failed", ["test", "build", "build"], id="own-check-fails"),
    pytest.param([B_TEST], [{**B_GOOD, **B_LINT_TEST}], "builder_changed_tests", ["test", "build"], id="builder-changes-tests"),
    pytest.param([B_TEST], [{**B_GOOD, "factory.toml": "x"}], "changed_protected_files", ["test", "build"], id="builder-changes-settings"),
    pytest.param([B_TEST], [{**B_GOOD, ".github/workflows/x.yml": "x"}], "changed_protected_files", ["test", "build"], id="builder-changes-protected"),
    pytest.param([GOOD_TEST], [], "tester_out_of_scope", ["test"], id="tester-in-the-old-folder"),
])
def test_product_with_its_own_settings(backend_run, test, code, status, calls):
    rec = backend_run.build(test, code)
    assert (rec["status"], backend_run.agents.calls) == (status, calls)
    assert backend_run.prs == (["factory/r1"] if status == "pr_open" else [])
    if status != "tester_out_of_scope":
        assert rec["tests"]["failed_before_code"] == ["test_ac1_x"]
    if status.endswith("_check_failed"):  # the product's own checks can be retried on the same plan too
        assert backend_run.build([B_TEST], [B_GOOD])["status"] == "pr_open"


def test_a_broken_settings_file_stops_before_any_agent_runs(backend_run):
    (backend_run.repo / "factory.toml").write_text('tests = ["tests"]\n')
    f.git(backend_run.repo, "commit", "-qam", "broken settings")
    f.save_record(backend_run.dir, {**f.load_record(backend_run.dir), "start_commit": f.git(backend_run.repo, "rev-parse", "HEAD")})
    with pytest.raises(SystemExit, match="factory.toml has a problem"):
        backend_run.build([B_TEST], [B_GOOD])
    assert backend_run.agents.calls == []
