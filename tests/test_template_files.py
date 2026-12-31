"""The app template's briefs check, and its copies of the factory's files."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

import product_settings as ps

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "app-template"
NAME = "2027-01-04-add-notes.md"


def brief(**changes):
    """The brief form, filled in."""
    text = (TEMPLATE / "briefs/TEMPLATE.md").read_text()
    text = text.replace("{{YYYY-MM-DD-short-name, same as the file name}}", NAME.removesuffix(".md"))
    text = re.sub(r"\{\{(only features).*?\}\}", "none", text)
    text = re.sub(r"\{\{[^{}]*\}\}", "Something.", text.replace("{{...}}", ""))
    for old, new in changes.values():
        assert old in text
        text = text.replace(old, new)
    return text


def check(tmp_path, text, name=NAME):
    (tmp_path / name).write_text(text)
    return subprocess.run([sys.executable, TEMPLATE / "scripts/check_briefs.py", tmp_path / name], capture_output=True, text=True)


def test_the_filled_in_form_is_a_valid_brief(tmp_path):
    out = check(tmp_path, brief())
    assert out.returncode == 0, out.stdout


@pytest.mark.parametrize("change, message", [
    (("## Security\nSomething.", "## Security\n"), "section '## Security' is empty"),
    (("## Tenancy & data", "## Data"), "missing section '## Tenancy & data'"),
    (("- **AC-1**: ", "- "), "no acceptance criteria"),
    (("None.", "Which role?"), "open questions must be resolved"),
    (("status: ready", "status: draft"), "only 'ready' briefs may merge"),
    (("Something.", "{{later}}"), "unfilled template placeholder"),
])
def test_an_unfinished_brief_is_refused(tmp_path, change, message):
    out = check(tmp_path, brief(change=change))
    assert out.returncode == 1 and message in out.stdout, out.stdout


def test_every_brief_is_checked_whatever_its_name(tmp_path):
    out = check(tmp_path, brief(), "001-old-style.md")
    assert out.returncode == 1 and "file name must be" in out.stdout


def test_copies_are_the_same_as_the_factorys_own_files():
    for name in ("secret-check", "betterleaks.toml"):
        assert (TEMPLATE / ".github/secret-check" / name).read_text() == (ROOT / "docker" / name).read_text(), name


def test_ci_uses_the_same_versions_as_the_docker_image():
    ci, image = (TEMPLATE / ".github/workflows/ci.yml").read_text(), (ROOT / "Dockerfile").read_text()
    release = re.search(r"betterleaks/releases/download/(v[\d.]+)/", image)[1]
    assert f"/{release}/" in ci
    assert re.search(r"arch=x64 sha=(\w+)", image)[1] in ci
    assert f"image: postgres:{re.search(r'postgresql-(\d+)', image)[1]}\n" in ci
    assert f"node-version: {re.search(r'FROM node:(\d+)', image)[1]}\n" in ci


def test_agents_cannot_change_briefs_decisions_or_skills():
    settings = ps.parse((TEMPLATE / "factory.toml").read_text())
    assert {".claude/**", "briefs/**", "docs/decisions/**", "scripts/**", ".github/**"} <= set(settings.protected)
