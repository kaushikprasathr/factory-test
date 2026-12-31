"""secret-check in the real container. The made-up secrets are put together from parts, so this file holds none."""
import hashlib
import subprocess

import pytest
from test_docker import pytestmark  # noqa: F401  (needs Docker)

import factory_run as f

RANDOM = "Zk3vQ9xLr7TnB2mWc8Yd4HsJ6pFg1uEaXo5i"  # 36 characters
GITHUB = "ghp" + "_" + RANDOM


def check(repo, git=True):
    if git:
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["chmod", "-R", "a+rwX", str(repo)], check=True)
    # No network: it must not contact anyone.
    out = subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", f"{repo}:{f.REPO_IN_CONTAINER}", f.IMAGE,
                          "secret-check"], capture_output=True, text=True)
    return out.returncode, out.stdout + out.stderr


@pytest.mark.parametrize("text, rule", [
    pytest.param(f'token = "{GITHUB}"', "github-pat", id="github"),
    pytest.param(f'token = "{GITHUB}"  # betterleaks:allow gitleaks:allow', "github-pat", id="comment-has-no-effect"),
    pytest.param(f'url = "postgresql://admin:{RANDOM[:18]}@db.example.com/app"', "password-in-address", id="database-address"),
    pytest.param(f'key = "sb_secret_{RANDOM[:22]}_{RANDOM[22:30]}"', "supabase-secret-key", id="supabase"),
    pytest.param(f'headers = {{"Authorization": "Bearer {RANDOM}"}}', "bearer-token", id="login-token"),
])
def test_secrets_are_found_and_never_printed(tmp_path, text, rule):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text(text + "\n")
    # Settings files in the repo must not switch it off.
    for name in (".betterleaks.toml", ".gitleaks.toml"):
        (tmp_path / name).write_text("prefilter = 'true'\n")
    code, output = check(tmp_path)
    assert code == 3 and f"src/a.py:1: {rule}: " in output
    assert RANDOM[:18] not in output


def test_harmless_text_and_ignored_files_pass(tmp_path):
    (tmp_path / "a.py").write_text(
        'url = "postgresql+psycopg://app:app@localhost:5432/app_test"\npassword = os.environ["DB_PASSWORD"]\n'
        'address = f"postgresql://{user}:{password_from_env}@{host}/app"\n'
        f'sha256 = "{hashlib.sha256(b"x").hexdigest()}"\nheaders = {{"Authorization": f"Bearer {{token}}"}}\n')
    (tmp_path / ".gitignore").write_text(".env\n")
    (tmp_path / ".env").write_text(f"TOKEN={GITHUB}\n")
    assert check(tmp_path) == (0, "")


def test_a_founder_can_accept_one_value(tmp_path):
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github/secret-check-accepted").write_text(hashlib.sha256(GITHUB.encode()).hexdigest() + "\n")
    (tmp_path / "a.py").write_text(f'token = "{GITHUB}"\n')
    assert check(tmp_path) == (0, "")
    (tmp_path / "b.py").write_text(f'token = "{GITHUB[:-1]}k"\n')
    code, output = check(tmp_path)
    assert code == 3 and "b.py:1" in output and "a.py" not in output


def test_a_check_that_cannot_run_does_not_pass(tmp_path):
    code, output = check(tmp_path, git=False)
    assert code == 1 and "git could not list the files" in output
