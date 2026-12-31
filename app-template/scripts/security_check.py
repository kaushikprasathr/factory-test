"""Security check: test our own rules, then scan the backend and the frontend with two free tools.

- Opengrep runs our rules in security/. It follows a caller's value into helper functions, also in other files.
- Semgrep runs its public rules for Python and TypeScript, which Opengrep can't download.

Usage, from the top folder: python3 scripts/security_check.py
Exit 0: clean. Exit 1: findings, or one of our rules fails its own test. Exit 2: a tool could not run
(for example, no network: the public rules are downloaded from semgrep.dev on each run).

Opengrep is one program of about 170 MB. It is downloaded once to ~/.cache/opengrep, and its SHA-256 fingerprint is
checked on every run. Semgrep runs in its own environment, because installing it next to the app would change the
app's packages.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
RULES = "security/rules.yml"  # our own rules; their examples are in security/rules.py and security/rules.tsx
SCANNED = [folder for folder in ("backend", "frontend/src", "scripts") if (ROOT / folder).is_dir()]
# Tests may do what the app may not, such as sending another tenant's ID.
SKIPPED = ["--exclude=tests", "--exclude=.venv", "--exclude=node_modules"]

SEMGREP = ["uv", "tool", "run", "--quiet", "--from", "semgrep==1.190.0", "semgrep"]
SEMGREP_SCAN = ["scan", "--error", "--strict", "--disable-nosem", "--quiet", "--metrics=off", "--config", "p/python",
                "--config", "p/typescript", *SKIPPED]

OPENGREP_VERSION = "2.2.0"
OPENGREP_URL = f"https://github.com/opengrep/opengrep/releases/download/v{OPENGREP_VERSION}/"
OPENGREP_FILES = {  # (system, processor): (file in the release, its SHA-256 as listed by GitHub)
    ("Darwin", "arm64"): ("opengrep_osx_arm64", "d7883ca87e3f6370cf3c86719ac478c688bbc91a6a959b52ed513b4e55f26618"),
    ("Darwin", "x86_64"): ("opengrep_osx_x86", "764387bef0eab6ce0ce211c4e7c515530a772c1bd08c28e6863963bbe77035fc"),
    ("Linux", "aarch64"): ("opengrep_linux_aarch64", "135a399a546e555f386dec49fd66ccd4a569245d0e304b0109974c98d97470ca"),
    ("Linux", "x86_64"): ("opengrep_linux_x86", "c5c4eaa125fb86348107e90faedee4fb8dfcd69b02eede3d035a7dd798e73a74"),
}
OPENGREP_SCAN = ["scan", "--strict", "--disable-nosem", "--quiet", "--json", "--enable-interfile",
                 "--interfile-dedup-by=source-sink", "--config", RULES, *SKIPPED]


class CouldNotRun(Exception):
    pass


def fingerprint(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def opengrep() -> str:
    """Path of the pinned Opengrep, downloaded if it is missing or not the exact file we expect."""
    system = (platform.system(), platform.machine())
    if system not in OPENGREP_FILES:
        raise CouldNotRun(f"Opengrep {OPENGREP_VERSION} is not set up for {' '.join(system)}.")
    name, sha256 = OPENGREP_FILES[system]
    program = Path.home() / ".cache" / "opengrep" / OPENGREP_VERSION / "opengrep"
    if program.exists() and fingerprint(program) == sha256:
        return str(program)
    print(f"Downloading Opengrep {OPENGREP_VERSION} (once, about 170 MB)", flush=True)
    part = None
    try:
        program.parent.mkdir(parents=True, exist_ok=True)
        # A name of its own, moved into place when complete: two runs at once can't see half a file.
        with tempfile.NamedTemporaryFile(dir=program.parent, delete=False) as file:
            part = Path(file.name)
            with urllib.request.urlopen(OPENGREP_URL + name, timeout=60) as reply:
                while chunk := reply.read(1 << 20):
                    file.write(chunk)
        if fingerprint(part) != sha256:
            raise CouldNotRun("The downloaded Opengrep doesn't have the expected fingerprint. It was not used.")
        part.chmod(0o755)
        os.replace(part, program)
    except OSError as error:
        raise CouldNotRun(f"Opengrep could not be downloaded: {error}") from error
    finally:
        if part:
            part.unlink(missing_ok=True)
    return str(program)


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=ROOT, capture_output=True, text=True)


def scan_with_our_rules(program: str, *paths: str) -> list[dict[str, Any]]:
    """Findings of our rules. We count them ourselves: Opengrep 2.2.0 exits 0 when every finding has a `# nosemgrep`."""
    done = run([program, *OPENGREP_SCAN, *paths])
    try:
        findings: list[dict[str, Any]] = json.loads(done.stdout)["results"]
    except (ValueError, KeyError) as error:
        raise CouldNotRun(f"Opengrep failed (exit code {done.returncode})\n{done.stdout}{done.stderr}") from error
    if done.returncode != 0 and not findings:
        raise CouldNotRun(f"Opengrep failed (exit code {done.returncode})\n{done.stdout}{done.stderr}")
    return findings


def describe(finding: dict[str, Any]) -> str:
    extra = finding["extra"]
    text = f"{finding['path']}:{finding['start']['line']} {finding['check_id'].split('.')[-1]}\n  {extra['message']}"
    for step in extra.get("dataflow_trace") or []:
        if step["kind"] == "source":
            text += f"\n  The text comes from {step['location']['path']}:{step['location']['start']['line']}"
    return text


def test_our_rules(program: str) -> str | None:
    """What is wrong with our rules, or None if they flag and leave alone exactly what their examples say."""
    for examples in ("security/rules.py", "security/rules.tsx"):
        done = run([program, "scan", "--test", "--enable-interfile", "--config", RULES, examples])
        if done.returncode not in (0, 1):
            raise CouldNotRun(f"Opengrep failed (exit code {done.returncode})\n{done.stdout}{done.stderr}")
        if done.returncode == 1:
            return f"{done.stdout}{done.stderr}"
    return None


def main() -> int:
    ignore_files = [p for p in ROOT.rglob(".semgrepignore") if "node_modules" not in p.parts]
    if ignore_files:
        print(f"Remove {', '.join(str(p.relative_to(ROOT)) for p in ignore_files)}: it hides files from this check.")
        return 1
    try:
        program = opengrep()
        problem = test_our_rules(program)
        if problem:
            print(f"Our rules' own tests: failed\n{problem}".strip())
            return 1
        print("Our rules' own tests: passed")
        findings = scan_with_our_rules(program, *SCANNED)
    except CouldNotRun as error:
        print(f"{error}\nOpengrep could not run. Check the network (it is downloaded from github.com) and security/.")
        return 2
    print(f"Our rules (Opengrep): {'failed' if findings else 'passed'}")
    for finding in findings:
        print(describe(finding))

    public = run([*SEMGREP, *SEMGREP_SCAN, *SCANNED])
    if public.returncode not in (0, 1):
        print(f"Public rules (Semgrep): failed (exit code {public.returncode})\n{public.stdout}{public.stderr}".strip())
        print("Semgrep could not run. Check the network (it downloads rules from semgrep.dev).")
        return 1 if findings else 2
    print(f"Public rules (Semgrep): {'failed' if public.returncode else 'passed'}\n{public.stdout}".strip())
    return 1 if findings or public.returncode else 0


if __name__ == "__main__":
    sys.exit(main())
