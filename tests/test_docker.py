"""The real container for the tests and checks. Needs the agents' image; skipped if it isn't built.

On GitHub FACTORY_DOCKER_TESTS=1 is set, so a missing image fails there instead of being skipped.
"""
import os
import subprocess
from dataclasses import replace

import pytest

import factory_run as f
import product_settings as ps

has_image = subprocess.run(["docker", "image", "inspect", f.IMAGE], capture_output=True).returncode == 0
pytestmark = pytest.mark.skipif(not has_image and not os.environ.get("FACTORY_DOCKER_TESTS"), reason="image not built")

S = replace(ps.built_in("[tool.ruff]\n"), services=("postgres",))


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    repo = tmp_path_factory.mktemp("docker") / "repo"
    f.write_tiny_product(repo)
    repo.chmod(0o777)  # on Linux the container's user may have another ID than this one
    with pytest.MonkeyPatch.context() as m:
        m.setenv("CLAUDE_CODE_OAUTH_TOKEN", "not-a-real-token")
        f.start_checks(repo, S)
    yield repo
    subprocess.run(["docker", "rm", "-f", f.CHECKS_CONTAINER], capture_output=True)


def run(repo, *words):
    return f.in_checks(repo, list(words), S)


def psql(repo, sql):
    return run(repo, "psql", f.DATABASE_URL.replace("+psycopg", ""), "-v", "ON_ERROR_STOP=1", "-qAtc", sql)


def test_the_products_tests_and_checks_run(repo):
    assert f.run_tests(repo, S)["exit_code"] == 0
    assert f.run_checks(repo, S)["code_check"]["ok"]


def test_a_failing_check_shows_its_output(repo):
    (repo / "app" / "bad.py").write_text("import os\n")
    try:
        assert "app/bad.py:1:8: F401" in f.run_checks(repo, S)["code_check"]["output"]
    finally:
        (repo / "app" / "bad.py").unlink()


def test_no_login_reaches_the_container(repo):
    env = run(repo, "env").stdout
    assert "TOKEN" not in env and "not-a-real-token" not in env
    assert "DATABASE_URL=" in env


def test_the_database_is_empty_for_every_command(repo):
    assert psql(repo, "CREATE TABLE t (id int); INSERT INTO t VALUES (1); SELECT count(*) FROM t").stdout.strip() == "1"
    assert psql(repo, "SELECT to_regclass('t') IS NULL").stdout.strip() == "t"


def test_row_level_security_applies_to_the_products_user(repo):
    """With an administrator this would return 2: tests of tenant isolation would prove nothing."""
    out = psql(repo, """
        CREATE TABLE notes (tenant_id text, body text);
        INSERT INTO notes VALUES ('a', 'x'), ('b', 'y');
        ALTER TABLE notes ENABLE ROW LEVEL SECURITY;
        ALTER TABLE notes FORCE ROW LEVEL SECURITY;
        CREATE POLICY own_rows ON notes USING (tenant_id = current_setting('app.tenant'));
        SET app.tenant = 'a';
        SELECT count(*) FROM notes""")
    assert (out.stdout.strip(), out.stderr) == ("1", "")


def test_a_check_that_takes_too_long_counts_as_could_not_run(repo, monkeypatch):
    monkeypatch.setattr(f, "CHECK_TIMEOUT_S", 1)
    check = ps.Check("slow_check", "Slow", ps.Command(("sleep", "5")))
    assert f.check_text(f.run_check(repo, check, replace(S, services=()))) == "could not run"


def test_the_image_has_the_expected_versions(repo):
    assert run(repo, "claude", "--version").stdout.startswith("2.1.353")
    assert "16." in run(repo, "postgres", "--version").stdout
    assert run(repo, "sh", "-c", "~/.cache/opengrep/2.2.0/opengrep --version").stdout.strip() == "2.2.0"
