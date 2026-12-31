"""Runs every check and test in factory.toml, one after the other, like the factory does. GitHub runs this on each PR.

It needs the programs that .github/workflows/ci.yml installs. Exit code 0: all passed. 1: something failed.
"""
import shlex
import subprocess
import sys
import time
import tomllib
from pathlib import Path


def app_exists(settings: dict) -> bool:
    """False while the repo has only the template and briefs: then there is no code to check yet."""
    return any(Path(s.get("folder", "."), s["coverage"]).exists() for s in settings["suites"] if "coverage" in s)


def main() -> int:
    settings = tomllib.loads(Path("factory.toml").read_text())
    todo = [(c["label"], c["command"]) for c in settings.get("checks", []) if c["key"] == "secret_check"]
    if app_exists(settings):
        todo = [(c["label"], c["command"]) for c in settings.get("checks", [])]
        todo += [(f"Tests: {s['name']}", s["command"]) for s in settings["suites"]]
    else:
        print("There is no app code yet, so only the check for leaked secrets runs.")
    failed = []
    for label, command in todo:
        print(f"::group::{label}", flush=True)
        start = time.monotonic()
        if "postgres" in settings.get("services", []):
            subprocess.run(["reset-db"], check=True, stdout=subprocess.DEVNULL)
        code = subprocess.run(shlex.split(command)).returncode
        print(f"::endgroup::\n{'passed' if code == 0 else f'FAILED (exit code {code})'}: {label}, "
              f"{time.monotonic() - start:.0f} s", flush=True)
        if code:
            failed.append(label)
    if failed:
        print(f"::error::Failed: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
