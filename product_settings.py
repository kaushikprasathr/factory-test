"""What the factory needs to know about a product repo: where its tests are, and which commands check it.

A product repo describes itself in `factory.toml` at its root (see README, "Settings for a product repo").
Without that file the factory assumes one Python app with its tests in tests/, as it always did.

The host runs the commands in this file, so it is read from a reviewed commit on main, never from the
working tree or from a pull request, and no agent may change it.
"""
from __future__ import annotations

import re
import shlex
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

FILE = "factory.toml"
SERVICES = ("postgres",)  # what the factory's Docker image can start
SHELL_CHARACTERS = re.compile(r"[;&|<>$`\\\n*()]")


class SettingsError(Exception):
    pass


@dataclass(frozen=True)
class Command:
    """A command run from the repo root. `folder` is where it works, so file paths are passed relative to that."""
    words: tuple[str, ...]
    folder: str = ""

    def __str__(self) -> str:
        return shlex.join(self.words)

    @property
    def without_flags(self) -> str:
        """The command up to its trailing flags, e.g. "uv run pytest" for "uv run pytest -q"."""
        words = list(self.words)
        while len(words) > 1 and words[-1].startswith("-"):
            words.pop()
        return shlex.join(words)

    def owns(self, path: str) -> bool:
        return not self.folder or path.startswith(self.folder + "/")

    def relative(self, path: str) -> str:
        return path[len(self.folder) + 1:] if self.folder else path

    def host(self, *extra: str) -> list[str]:
        """The command as the host runs it: uv's own messages stay out of the output."""
        words = list(self.words)
        if words[:2] == ["uv", "run"] and "--quiet" not in words:
            words.insert(2, "--quiet")
        return [*words, *extra]


# The test runners the factory knows, and the test files each one runs.
RUNNERS = {"pytest": (".py",), "vitest": (".test.ts", ".test.tsx"), "playwright": (".spec.ts",)}


@dataclass(frozen=True)
class Suite:
    """One set of tests that one runner runs."""
    name: str
    command: Command
    coverage: str | None = None  # the package or folder to measure, e.g. "app"
    runner: str = "pytest"

    def files(self, paths: list[str]) -> list[str]:
        return [p for p in paths if p.endswith(RUNNERS[self.runner]) and self.command.owns(p)]


@dataclass(frozen=True)
class Check:
    """A check on the whole repo. The run's record holds its result under `key`; a failure gives "<key>_failed"."""
    key: str
    label: str
    command: Command
    advice: str = ""             # told to the agents, e.g. what they must not do to make it pass
    on_test_files: bool = False  # the tester also runs it, on the test files it changed
    file_types: tuple[str, ...] = (".py",)  # which of those files it can check
    cannot_run: tuple[int, ...] = ()  # exit codes that mean "the check itself could not run"

    def files(self, paths: list[str]) -> list[str]:
        return [p for p in paths if p.endswith(self.file_types) and self.command.owns(p)]


@dataclass(frozen=True)
class Settings:
    source: str
    tests: tuple[str, ...]             # only the tester may change these
    protected: tuple[str, ...]         # no agent may change these
    builder_commands: tuple[str, ...]  # what the builder's commands may start with
    suites: tuple[Suite, ...]
    checks: tuple[Check, ...]
    services: tuple[str, ...] = ()     # started next to the agents and the checks
    npm_folders: tuple[str, ...] = ()  # folders with a package.json; their packages are installed in the container

    def is_test(self, path: str) -> bool:
        return matches(path, self.tests)

    def is_protected(self, path: str) -> bool:
        return matches(path, self.protected)

    @property
    def tests_text(self) -> str:
        return ", ".join(p.removesuffix("**") for p in self.tests)


def matches(path: str, patterns: tuple[str, ...]) -> bool:
    """Same meaning as in Claude Code's file rules: `**` is any number of folders, `*` stays inside one."""
    return any(re.fullmatch(_regex(p), path) for p in patterns)


def _regex(pattern: str) -> str:
    out = ""
    for part in re.split(r"(\*\*/|\*\*|\*)", pattern):
        out += {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}.get(part, re.escape(part))
    return out


def load(repo: Path, commit: str, app_commit: str | None = None) -> Settings:
    """Settings from factory.toml at a reviewed commit. If it isn't there: the built-in ones, with the checks
    that app_commit (default: the same commit) uses."""
    text = _file_at(repo, commit, FILE)
    if text is not None:
        return parse(text)
    app = app_commit or commit
    return built_in(_file_at(repo, app, "pyproject.toml") or "",
                    _file_at(repo, app, "scripts/security_check.py") is not None)


def _file_at(repo: Path, commit: str, path: str) -> str | None:
    """A file's text at a commit, or None if the commit doesn't have it."""
    listed = subprocess.run(["git", "-C", str(repo), "ls-tree", "--name-only", commit, "--", path],
                            capture_output=True, text=True)
    if listed.returncode != 0:
        raise SettingsError(f"can't read commit {commit}: {listed.stderr.strip()}")
    if not listed.stdout.strip():
        return None
    return subprocess.run(["git", "-C", str(repo), "show", f"{commit}:{path}"],
                          check=True, capture_output=True, text=True).stdout


def built_in(config_text: str = "", has_security_check: bool = False) -> Settings:
    """One Python app: tests in tests/, plus the checks its pyproject.toml and scripts/ show it uses."""
    checks = []
    if "[tool.ruff" in config_text:
        checks.append(Check("code_check", "Code check (ruff)", _command("uv run ruff check"), on_test_files=True,
                            advice="fix what it finds, don't silence it or change ruff's settings"))
    if "[tool.mypy" in config_text:
        checks.append(Check("type_check", "Type check (mypy)", _command("uv run mypy"),
                            advice="fix the types, don't hide an error with `# type: ignore`, `Any`, `cast` or by "
                                   "changing mypy's settings"))
    if has_security_check:
        checks.append(Check("security_check", "Security check", _command("uv run python scripts/security_check.py"),
                            cannot_run=tuple(range(2, 256)),
                            advice="fix the code, never use `# nosemgrep`, and don't change the script or the rules in "
                                   "semgrep/ unless the brief asks for it"))
    return Settings(source="built-in", tests=("tests/**",), protected=(FILE,), builder_commands=("uv run",),
                    suites=(Suite("tests", _command("uv run pytest -q"), coverage="app"),), checks=tuple(checks))


# ---------------------------------------------------------------------------- reading factory.toml

def parse(text: str) -> Settings:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise SettingsError(f"not valid TOML: {e}") from e
    _only(data, {"tests", "protected", "builder_commands", "suites", "checks", "services", "npm_folders"}, "the file")
    tests = _patterns(data, "tests", required=True)
    protected = tuple(dict.fromkeys((FILE, *_patterns(data, "protected"))))
    builder = tuple(_strings(data, "builder_commands", "the file", required=True))
    for prefix in builder:
        _command(prefix)

    services = tuple(_strings(data, "services", "the file"))
    if unknown := sorted(set(services) - set(SERVICES)):
        raise SettingsError(f"services: the factory doesn't have {', '.join(unknown)}, only {', '.join(SERVICES)}")

    npm_folders = tuple(f.rstrip("/") for f in _strings(data, "npm_folders", "the file"))
    for folder in npm_folders:
        if not re.fullmatch(r"[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*", folder):
            raise SettingsError(f"npm_folders: {folder!r} must be a plain folder name inside the repo")

    suites, checks = [], []
    for i, item in enumerate(_tables(data, "suites", required=True), 1):
        where = f"suite {i}"
        _only(item, {"name", "runner", "command", "folder", "coverage"}, where)
        runner = _string(item, "runner", where)
        if runner not in RUNNERS:
            raise SettingsError(f"{where}: runner must be one of {', '.join(RUNNERS)}")
        suites.append(Suite(_string(item, "name", where), _table_command(item, where),
                            _string(item, "coverage", where, required=False) or None, runner))
    for i, item in enumerate(_tables(data, "checks"), 1):
        where = f"check {i}"
        _only(item, {"key", "label", "command", "folder", "advice", "on_test_files", "file_types", "cannot_run"}, where)
        key = _string(item, "key", where)
        if not re.fullmatch(r"[a-z][a-z0-9_]*_check", key):
            raise SettingsError(f"{where}: key {key!r} must be lowercase and end in _check, e.g. \"type_check\"")
        on_tests = item.get("on_test_files", False)
        if not isinstance(on_tests, bool):
            raise SettingsError(f"{where}: on_test_files must be true or false")
        types = tuple(_strings(item, "file_types", where)) or (".py",)
        if not all(re.fullmatch(r"(\.[a-z]+)+", t) for t in types):
            raise SettingsError(f"{where}: file_types must be endings such as \".ts\"")
        codes = item.get("cannot_run", [])
        if not isinstance(codes, list) or not all(type(c) is int and c > 0 for c in codes):
            raise SettingsError(f"{where}: cannot_run must be a list of exit codes above 0")
        checks.append(Check(key, _string(item, "label", where), _table_command(item, where),
                            _string(item, "advice", where, required=False), on_tests, types, tuple(codes)))

    for what, names in (("suite names", [s.name for s in suites]), ("check keys", [c.key for c in checks])):
        if len(set(names)) != len(names):
            raise SettingsError(f"{what} must be different from each other")
    # The builder is told to run all of these, so its limits must allow them.
    for command in [s.command for s in suites] + [c.command for c in checks]:
        if not any(command.words[:len(p)] == p for p in (tuple(shlex.split(b)) for b in builder)):
            raise SettingsError(f"`{command}` doesn't start with one of builder_commands, so the builder couldn't run it")
    return Settings(FILE, tests, protected, builder, tuple(suites), tuple(checks), services, npm_folders)


def _command(text: str, folder: str = "") -> Command:
    # Commands run without a shell, and agents may run only one at a time.
    if SHELL_CHARACTERS.search(text):
        raise SettingsError(f"`{text}` must be one plain command, without shell characters")
    try:
        words = tuple(shlex.split(text))
    except ValueError as e:
        raise SettingsError(f"`{text}`: {e}") from e
    if not words:
        raise SettingsError("a command is empty")
    return Command(words, folder)


def _table_command(item: dict, where: str) -> Command:
    folder = _string(item, "folder", where, required=False).rstrip("/")
    if folder:
        _inside_repo(folder, where)
    return _command(_string(item, "command", where), folder)


def _patterns(data: dict, key: str, required: bool = False) -> tuple[str, ...]:
    patterns = tuple(_strings(data, key, "the file", required))
    for p in patterns:
        _inside_repo(p, key)
        # A pattern without a folder means something else to Claude Code (a match in any folder).
        if "/" not in p.rstrip("/") or p.endswith("/"):
            raise SettingsError(f"{key}: write {p!r} as a folder and a pattern, e.g. \"tests/**\"")
        if re.search(r"[?\[\]{}!(),\s]", p):
            raise SettingsError(f"{key}: {p!r} may use only * and ** as wildcards")
    return patterns


def _inside_repo(path: str, where: str) -> None:
    if path.startswith(("/", "~")) or ".." in path.split("/"):
        raise SettingsError(f"{where}: {path!r} must stay inside the repo")


def _only(data: dict, allowed: set[str], where: str) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise SettingsError(f"{where}: unknown setting {', '.join(unknown)}")


def _string(data: dict, key: str, where: str, required: bool = True) -> str:
    value = data.get(key, "")
    if not isinstance(value, str) or (required and not value.strip()):
        raise SettingsError(f"{where}: {key} must be text" + (" and is required" if required else ""))
    return value


def _strings(data: dict, key: str, where: str, required: bool = False) -> list[str]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value) or (required and not value):
        raise SettingsError(f"{where}: {key} must be a list of text" + (" and is required" if required else ""))
    return value


def _tables(data: dict, key: str, required: bool = False) -> list[dict]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value) or (required and not value):
        raise SettingsError(f"write {key} as [[{key}]]" + (", at least one" if required else ""))
    return value
