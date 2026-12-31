"""The template's package audit: the exact command of the GitHub check, on lock files with a known hole.

The template's own packages aren't tested here: a new hole in one of them would block unrelated work.
"""
import re
import subprocess
import textwrap
from pathlib import Path

import pytest
from test_docker import pytestmark  # noqa: F401  (needs Docker)

TEMPLATE = Path(__file__).parent.parent / "app-template"
WORKFLOW = (TEMPLATE / ".github/workflows/package_audit.yml").read_text()
COMMAND = textwrap.dedent(WORKFLOW.split("- run: |\n")[1])
NPM = """{"name": "x", "version": "0.0.0", "lockfileVersion": 3, "packages": {
  "": {"name": "x", "version": "0.0.0", "dependencies": {"minimist": "%s"}}, "node_modules/minimist": {"version": "%s"}}}"""
UV = """version = 1
requires-python = ">=3.12"

[[package]]
name = "jinja2"
version = "%s"
source = { registry = "https://pypi.org/simple" }
"""
HOLE = "GHSA-xvch-5gv4-984h"  # minimist 1.2.5
ACCEPT = f'[[IgnoredVulns]]\nid = "{HOLE}"\nignoreUntil = %s\nreason = "No fix yet"\n'


@pytest.mark.parametrize("minimist, jinja2, accepted, found", [
    pytest.param("1.2.5", "3.1.2", None, {"minimist", "jinja2"}, id="both-lock-files-are-read"),
    pytest.param("1.2.5", None, "2999-01-01", set(), id="accepted-until-a-date"),
    pytest.param("1.2.5", None, "2026-01-01", {"minimist"}, id="the-date-has-passed"),
])
def test_known_holes(tmp_path, minimist, jinja2, accepted, found):
    for folder in ("backend", "frontend", ".github"):
        (tmp_path / folder).mkdir()
    (tmp_path / "frontend/package-lock.json").write_text(NPM % (minimist, minimist))
    (tmp_path / "backend/uv.lock").write_text(UV % jinja2 if jinja2 else UV.split("[[")[0])
    settings = (TEMPLATE / ".github/osv-scanner.toml").read_text()
    (tmp_path / ".github/osv-scanner.toml").write_text(settings + (ACCEPT % accepted if accepted else ""))
    # Another settings file must not count.
    (tmp_path / "frontend/osv-scanner.toml").write_text(ACCEPT % "2999-01-01")
    out = subprocess.run(["bash", "-c", COMMAND], cwd=tmp_path, capture_output=True, text=True)
    assert (out.returncode, set(re.findall(r"\| (minimist|jinja2) ", out.stdout))) == (1 if found else 0, found), out.stderr


def test_the_example_in_the_settings_file_is_valid(tmp_path):
    import tomllib
    lines = (TEMPLATE / ".github/osv-scanner.toml").read_text().splitlines()
    example = "\n".join(x.removeprefix("# ") for x in lines if re.match(r"# (\[\[|\w+ = )", x))
    assert set(tomllib.loads(example)["IgnoredVulns"][0]) == {"id", "ignoreUntil", "reason"}
