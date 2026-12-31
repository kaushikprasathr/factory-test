"""Reading factory.toml: what is accepted, what is refused, and the limits agents get from it."""
import pytest
from test_build import FACTORY_TOML

import factory_run as f
import product_settings as ps


def test_built_in_limits_are_the_same_as_before():
    s = ps.built_in("[tool.ruff]\n[tool.mypy]\n", has_security_check=True)
    assert [str(c.command) for c in s.checks] == [
        "uv run ruff check", "uv run mypy", "uv run python scripts/security_check.py"]
    tester, builder, planner = (f.stage_tools(x, s) for x in ("test", "build", "plan"))
    assert tester["allow"] == ["Read", "Grep", "Glob", "Edit(tests/**)", "Write(tests/**)", "Bash(uv run pytest *)",
                               "Bash(uv run ruff check *)"]
    assert builder["allow"] == ["Read", "Grep", "Glob", "Edit", "Write", "Bash(uv run *)"]
    assert builder["deny"][:2] == ["Edit(tests/**)", "Write(tests/**)"]
    assert planner == {"tools": "Read,Grep,Glob", "allow": ["Read", "Grep", "Glob"], "deny": [], "repo_ro": True}


@pytest.mark.parametrize("stage", ["test", "build", "fixtest", "fix"])
def test_no_agent_may_edit_the_settings(stage):
    for s in (ps.built_in(), ps.parse(FACTORY_TOML)):
        assert {"Edit(factory.toml)", "Write(factory.toml)"} <= set(f.stage_tools(stage, s)["deny"])


def test_agents_get_the_commands_from_the_file():
    s = ps.parse(FACTORY_TOML)
    assert "Bash(uv run --directory backend pytest *)" in f.stage_tools("test", s)["allow"]
    assert not any("check_docs" in x for x in f.stage_tools("test", s)["allow"])  # not meant for test files
    assert "`uv run --directory backend pytest -q`" in f.tester_commands(s)
    assert "check_docs.py" in f.builder_commands(s)


@pytest.mark.parametrize("path, pattern, expected", [
    ("tests/test_a.py", "tests/**", True),
    ("tests/sub/test_a.py", "tests/**", True),
    ("app/tests/test_a.py", "tests/**", False),
    ("tests_old/a.py", "tests/**", False),
    ("frontend/src/a/B.test.tsx", "frontend/src/**/*.test.tsx", True),
    ("frontend/src/B.test.tsx", "frontend/src/**/*.test.tsx", True),
    ("frontend/src/B.tsx", "frontend/src/**/*.test.tsx", False),
    ("frontend/src/BXtest.tsx", "frontend/src/**/*.test.tsx", False),
])
def test_patterns(path, pattern, expected):
    assert ps.matches(path, (pattern,)) is expected


@pytest.mark.parametrize("old, new, message", [
    ('["backend/tests/**"]', '["tests"]', "a folder and a pattern"),
    ('["backend/tests/**"]', '["../x/**"]', "inside the repo"),
    ('["backend/tests/**"]', '["a/**", "b/{x,y}"]', "wildcards"),
    ('["backend/tests/**"]', "[]", "is required"),
    ('runner = "pytest"', 'runner = "jest"', 'must be one of pytest, vitest, playwright'),
    ("pytest -q", "pytest -q; rm x", "one plain command"),
    ('builder_commands = ["uv run"]', 'builder_commands = ["npm run"]', "couldn't run it"),
    ('key = "docs_check"', 'key = "code_check"', "different from each other"),
    ('key = "docs_check"', 'key = "docs"', "end in _check"),
    ("cannot_run = [2]", "cannot_run = [0]", "above 0"),
    ('protected = ', 'services = ["mysql"]\nprotected = ', "doesn't have mysql"),
    ('protected = ', 'npm_folders = ["../x"]\nprotected = ', "plain folder name"),
    ("on_test_files = true", 'on_test_files = true\nfile_types = ["ts"]', "endings such as"),
    ("on_test_files = true", "on_tests = true", "unknown setting on_tests"),
    ("[[suites]]", "[suites]", "as \\[\\[suites\\]\\]"),
    ('name = "backend"', "name = backend", "not valid TOML"),
])
def test_mistakes_in_the_file_are_refused(old, new, message):
    assert old in FACTORY_TOML
    with pytest.raises(ps.SettingsError, match=message):
        ps.parse(FACTORY_TOML.replace(old, new))
