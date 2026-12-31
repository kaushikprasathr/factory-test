"""Whole `fix` rounds with fake agents. Pushes go to a temporary local repo."""
import argparse
import types

import pytest

import factory_run as f

GOOD_TEST = {"tests/test_fix.py": "def test_fix_x():\n    assert 1 + 1 == 2\n"}
LINT_TEST = {"tests/test_fix.py": "import os\n\n\ndef test_fix_x():\n    assert 1 + 1 == 2\n"}
GOOD = {"app/extra.py": "VALUE = 1\n"}
LINT = {"app/extra.py": "import os\n\nVALUE = 1\n"}
BAD_TYPE = {"app/extra.py": "def label() -> str:\n    return 1\n"}
FINDING = {"id": "F1", "kind": "note", "source": "test", "title": "x", "text": "x", "body": "x", "path": "x", "line": 1}


@pytest.fixture
def fix(product, agents, tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    f.git(product, "clone", "-q", "--bare", str(product), str(origin))
    f.git(product, "remote", "add", "origin", str(origin))
    f.git(product, "fetch", "-q", "origin")
    f.git(product, "checkout", "-q", "-b", "feat")
    comments = []

    def gh_json(repo, *args):
        if args[0] == "repo":
            return {"nameWithOwner": "x/y"}
        return {"number": 1, "state": "OPEN", "headRefName": "feat", "headRefOid": "x", "isCrossRepository": False,
                "title": "t", "url": "u", "files": [], "comments": [], "commits": []}

    monkeypatch.setattr(f, "gh_json", gh_json)
    monkeypatch.setattr(f, "github_identity", lambda: {"login": "tester", "id": 1})
    monkeypatch.setattr(f, "collect_findings", lambda repo, pr: [FINDING])
    monkeypatch.setattr(f, "pick_findings", lambda findings: findings)
    monkeypatch.setattr(f, "findings_text", lambda findings: "F1: x")
    monkeypatch.setattr(f, "resolve_threads", lambda repo, rec: rec.update(threads_resolved=[]))
    monkeypatch.setattr(f, "post_fix_comment", lambda repo, rec, settings: comments.append(rec["round"]))

    def go(test, code):
        f.git(product, "push", "-q", "origin", "feat")
        before = f.git(origin, "rev-parse", "feat")
        agents.script = {"fixtest": list(test), "fix": list(code)}
        try:
            f.cmd_fix(argparse.Namespace(repo=str(product), pr=1))
        except SystemExit:
            pass
        rec = f.load_record(next(f.RUNS.iterdir()))
        return rec["status"], agents.calls, f.git(origin, "rev-parse", "feat") != before

    return types.SimpleNamespace(go=go, repo=product, comments=comments)


@pytest.mark.parametrize("test, code, status, calls", [
    pytest.param([GOOD_TEST], [GOOD], "pushed", ["fixtest", "fix"], id="clean"),
    pytest.param([LINT_TEST, GOOD_TEST], [GOOD], "pushed", ["fixtest", "fixtest", "fix"], id="tester-fixes-ruff"),
    pytest.param([GOOD_TEST], [LINT, GOOD], "pushed", ["fixtest", "fix", "fix"], id="fixer-fixes-ruff"),
    pytest.param([LINT_TEST, LINT_TEST], [], "tester_code_check_failed", ["fixtest", "fixtest"], id="tester-fails-twice"),
    pytest.param([GOOD_TEST], [LINT, LINT], "code_check_failed", ["fixtest", "fix", "fix"], id="fixer-fails-twice"),
    pytest.param([GOOD_TEST], [BAD_TYPE, GOOD], "pushed", ["fixtest", "fix", "fix"], id="fixer-fixes-types"),
    pytest.param([GOOD_TEST], [BAD_TYPE, BAD_TYPE], "type_check_failed", ["fixtest", "fix", "fix"], id="types-fail-twice"),
])
def test_fix_round(fix, test, code, status, calls):
    pushed = status == "pushed"
    assert fix.go(test, code) == (status, calls, pushed)
    assert fix.comments == ([1] if pushed else [])


@pytest.mark.parametrize("old", ["import os\n", BAD_TYPE["app/extra.py"]], ids=["ruff", "types"])
def test_old_problem_does_not_block_the_round(fix, old):
    (fix.repo / "app" / "old.py").write_text(old)
    f.git(fix.repo, "add", "-A")
    f.git(fix.repo, "commit", "-qm", "old problem")
    assert fix.go([GOOD_TEST], [GOOD]) == ("pushed", ["fixtest", "fix"], True)


def test_settings_come_from_main_not_from_the_pr(fix):
    """A PR that swaps the checks for a command that always passes must still meet main's checks."""
    (fix.repo / "factory.toml").write_text(
        'tests = ["tests/**"]\nbuilder_commands = ["uv run"]\n'
        '[[suites]]\nname = "x"\nrunner = "pytest"\ncommand = "uv run python -c pass"\n')
    f.git(fix.repo, "add", "-A")
    f.git(fix.repo, "commit", "-qm", "weaker settings")
    assert fix.go([GOOD_TEST], [LINT, LINT]) == ("code_check_failed", ["fixtest", "fix", "fix"], False)


@pytest.mark.parametrize("workflow, command", [("code_review.yml", "/code-review"), ("claude_review.yml", "/claude-review")])
def test_the_review_is_asked_for_by_the_name_the_product_uses(tmp_path, monkeypatch, workflow, command):
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/workflows" / workflow).write_text("")
    sent = []
    monkeypatch.setattr(f.subprocess, "run", lambda words, **_: sent.append(words[-1]))
    record = {"round": 1, "run_id": "r", "approval": {"by": "x"}, "fixed": [], "chosen": [], "threads_resolved": [],
              "tests": {"files": []}, "fixer_changed_tests": False, "host_tests": {"tail": []}, "pr": 1}
    f.post_fix_comment(tmp_path, record, f.product_settings.built_in())
    assert sent[-1] == command
