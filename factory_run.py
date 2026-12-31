"""Lean AI software factory: Claude Code on a Team seat (no API key).

brief -> plan (read-only) -> human approval -> tests -> build -> PR.
Each agent stage runs `claude -p` (Claude Code, headless) inside a pinned Docker image
(see Dockerfile). This host script checks freshness and approvals, runs tests, commits,
pushes and opens the PR. The agent never holds the GitHub token.

Usage (run from the factory repo root):
  uv run factory_run.py smoke                                         # check login + tool limits (~1 min)
  uv run factory_run.py plan    --repo ../provenant-test --brief briefs/003-x.md
  uv run factory_run.py approve --run <run-id>   # approver = GitHub login in gh-factory
  uv run factory_run.py build   --run <run-id>   # tester, then builder; pushes factory/<run-id>, opens a PR
  uv run factory_run.py fix     --repo ../provenant-test --pr <N>   # review/CI findings -> tester -> fixer -> same PR

Login: CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`, your own seat) in ./.env or the environment.
ANTHROPIC_API_KEY is never passed to the container, so usage always lands on the seat.
"""
from __future__ import annotations

import argparse
import atexit
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from dotenv import load_dotenv

import product_settings
from product_settings import Check, Settings

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"
# Factory GitHub identity lives in its own gh config dir, separate from other accounts.
GH_CONFIG_DIR = Path(os.environ.get("FACTORY_GH_CONFIG_DIR", Path.home() / ".config" / "gh-factory"))
IMAGE = "factory-claude:2.1.353-opengrep2.2.0-pg16-npm-pw1.66.1-bl2.0.3"  # built from ./Dockerfile; versions pinned
# One model per stage: stronger model plans, cheaper model codes.
PLAN_MODEL = "claude-opus-5-5"
BUILD_MODEL = "claude-sonnet-5-6"
TEST_MODEL = "claude-sonnet-5-6"
# Per-stage limits. On a seat there is no bill, so the dollar figure is Claude Code's own
# API-equivalent estimate; it still stops a runaway stage. Turns are a second, hard limit.
_ALL = os.environ.get("FACTORY_BUDGET_USD")
PLAN_BUDGET_USD = float(os.environ.get("FACTORY_PLAN_BUDGET_USD", _ALL or "2.00"))
BUILD_BUDGET_USD = float(os.environ.get("FACTORY_BUILD_BUDGET_USD", _ALL or "1.00"))
TEST_BUDGET_USD = float(os.environ.get("FACTORY_TEST_BUDGET_USD", _ALL or "1.00"))
MAX_TURNS = {"plan": 60, "test": 60, "build": 80, "fixtest": 60, "fix": 80}
MAX_FIX_ROUNDS = 2  # after this, a human takes over
STAGE_TIMEOUT_S = 30 * 60
CHECK_TIMEOUT_S = 15 * 60  # one run of the tests or of a check
DATABASE_URL = "postgresql+psycopg://app:app@localhost:5432/app_test"  # the test database inside the container
REPO_IN_CONTAINER = "/workspace/repo"
PLAN_PROMPT = (HERE / "prompts" / "plan.md").read_text()

# Given to the tester in both the build and the fix round.
BEHAVIOUR_ONLY = (
    "Test only what the app does. Never test how files are written: no tests that read source code or check "
    "formatting, blank lines, comments, or that a file is unchanged. If a finding or requirement is only about "
    "that (for example a stray edit or a missing document), write no test for it and say so."
)

# The permission rules refuse anything else. Saying so up front saves the turns an agent loses on refused calls.
COMMAND_STYLE = (
    "Run ONE command per Bash call, starting exactly as shown above. Don't join commands (`;`, `&&`, `|`), add `echo`, `cd` or "
    "`git`, or write a file from the shell (`>`): the whole call can be refused, which wastes a turn. Create and "
    "change files only with the Write and Edit tools, and look at files with Read, Grep and Glob."
)


def stage_tools(stage: str, s: Settings) -> dict:
    """What each agent may do. Claude Code enforces these (dontAsk mode denies anything not allowed, except its
    built-in read-only commands such as cat and ls); the host re-checks the result afterwards."""
    if stage == "plan":  # read only. The repo is also mounted read-only; the plan comes back as its reply.
        return {"tools": "Read,Grep,Glob", "allow": ["Read", "Grep", "Glob"], "deny": [], "repo_ro": True}
    allow = ["Read", "Grep", "Glob"]
    protected = [f"{tool}({p})" for p in s.protected for tool in ("Edit", "Write")]
    test_files = [f"{tool}({p})" for p in s.tests for tool in ("Edit", "Write")]
    if stage in ("test", "fixtest"):  # writes only tests; runs only the tests and the checks meant for test files
        commands = [x.command for x in s.suites] + [c.command for c in s.checks if c.on_test_files]
        allow += test_files + [f"Bash({c.without_flags} *)" for c in commands]
        deny = protected
    else:  # builder and fixer: write anything except tests, and run only the product's own tools
        allow += ["Edit", "Write"] + [f"Bash({c} *)" for c in s.builder_commands]
        deny = test_files + protected
    if "postgres" in s.services:
        allow.append("Bash(reset-db)")
    return {"tools": "Read,Grep,Glob,Edit,Write,Bash", "allow": allow, "deny": deny, "repo_ro": False}


def suites_text(s: Settings) -> str:
    return " and ".join(f"`{x.command}`" for x in s.suites)


def folder_note(s: Settings) -> str:
    folders = sorted({c.folder for c in [x.command for x in s.suites] + [x.command for x in s.checks] if c.folder})
    return (f" When a command works in a folder ({', '.join(folders)}), give it file paths relative to that folder."
            if folders else "")


def database_note(s: Settings) -> str:
    return (" A PostgreSQL 16 test database is running; its address is in the environment variable DATABASE_URL. "
            "`reset-db` empties it; you may run that too. The factory empties it before each of its own test runs."
            if "postgres" in s.services else "")


def naming_rule(s: Settings, prefix: str) -> str:
    """How the tester names a test, for each runner: `prefix` is "acN" or "fix"."""
    title = f'test("{prefix.replace("ac", "AC-")}: <what>", ...)'
    rules = {"pytest": f"test_{prefix}_<what>", "vitest": title, "playwright": title}
    runners: dict[str, list[str]] = {}  # rule -> the runners it is for
    for suite in s.suites:
        runners.setdefault(rules[suite.runner], []).append(suite.runner)
    return " or ".join(rule + (f" ({', '.join(dict.fromkeys(names))})" if len(runners) > 1 else "")
                       for rule, names in runners.items())


def runner_notes(s: Settings) -> str:
    used = {x.runner for x in s.suites}
    notes = ""
    if "pytest" in used:
        notes += ("- Hypothesis is available for property-based tests in Python; use it where many inputs of one shape "
                  "must behave the same.\n")
    if "vitest" in used:
        notes += ("- Test a screen the way a person uses it: find things by role, label or text with Testing Library, and act "
                  "with user-event. Name these files `*.test.tsx` or `*.test.ts`; other files don't run. Write each title "
                  "as plain text inside `test(...)`. Don't use snapshots.\n")
    if "playwright" in used:
        notes += ("- Browser tests (Playwright, `*.spec.ts`) open the real app, with its API and database. They are slow, so "
                  "write only a few: one for the main path of the brief, and one for each criterion that no smaller test "
                  "can show. All of them share one database in a run, so give each test its own data. Never wait a fixed time.\n")
    return notes


def tester_commands(s: Settings) -> str:
    extra = [c for c in s.checks if c.on_test_files]
    text = f"Run tests with {suites_text(s)}, followed by a test file."
    if extra:
        text += (f" Also run {' and '.join(f'`{c.command} <file>`' for c in extra)} on every test file you changed and "
                 "fix what it finds: the builder can't change your files, so a finding left there stops the run.")
    return f"{text}{folder_note(s)}{database_note(s)} These are the only commands allowed. {COMMAND_STYLE}"


def builder_commands(s: Settings) -> str:
    text = (f"Run the tests with {suites_text(s)} (only commands that start with "
            f"{' or '.join(f'`{c}`' for c in s.builder_commands)} are allowed).")
    if s.checks:
        text += " These checks must pass too:" + "".join(
            f"\n- `{c.command}`" + (f": {c.advice}." if c.advice else "") for c in s.checks)
        text += "\nIf a check finds something in a test file, leave it and report it."
    return f"{text}{folder_note(s)}{database_note(s)} {COMMAND_STYLE}"


def load_settings(repo: Path, commit: str, app_commit: str | None = None) -> Settings:
    try:
        return product_settings.load(repo, commit, app_commit)
    except product_settings.SettingsError as e:
        sys.exit(f"The product repo's {product_settings.FILE} has a problem (nothing was spent): {e}")


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def gh_env() -> dict:
    return {**os.environ, "GH_CONFIG_DIR": str(GH_CONFIG_DIR)}


def open_prs(repo: Path) -> list[dict] | None:
    """Open PRs on the product repo: work in flight that main does not show yet. None if GitHub can't be read."""
    proc = subprocess.run(
        ["gh", "pr", "list", "--state", "open", "--limit", "50",
         "--json", "number,title,author,headRefName,files,url"],
        cwd=repo, env=gh_env(), capture_output=True, text=True,
    )
    if proc.returncode != 0:
        return None
    return [
        {"number": p["number"], "title": p["title"], "author": (p.get("author") or {}).get("login"),
         "branch": p["headRefName"], "url": p["url"], "files": [f["path"] for f in p.get("files") or []]}
        for p in json.loads(proc.stdout or "[]")
    ]


def builds_on(brief_text: str) -> list[str]:
    """Feature IDs from the brief's front matter `builds_on: [...]` (stems or docs/features paths; 'none' = independent)."""
    m = re.search(r"^builds_on:\s*\[(.*?)\]\s*$", brief_text, re.M)
    if not m:
        return []
    items = [x.strip().strip("'\"") for x in m.group(1).split(",")]
    return [Path(x).stem for x in items if x and x.lower() != "none"]


def plan_blockers(repo: Path, brief_text: str, in_flight: list[dict] | None, me: str, parallel: bool) -> list[str]:
    """Reasons not to plan yet: a feature this brief builds on is not merged, or I already have an open code PR."""
    problems = []
    for feature in builds_on(brief_text):
        if (repo / "docs" / "features" / f"{feature}.md").is_file():
            continue
        where = [p for p in in_flight or [] if f"docs/features/{feature}.md" in p["files"]]
        problems.append(
            f"This brief builds on '{feature}', which is not on main"
            + (f": it is still in open PR #{where[0]['number']} ({where[0]['url']}). Merge that PR first."
               if where else ". Check the builds_on list in the brief.")
        )
    mine = [p for p in in_flight or [] if p["author"] == me and p["branch"].startswith("factory/")]
    if mine and not parallel:
        p = mine[0]
        problems.append(
            f"You already have an open factory code PR #{p['number']} ({p['url']}). Merge it first, "
            "or, if the two features are independent, plan again with --parallel."
        )
    return problems


def in_flight_text(prs: list[dict]) -> str:
    """Short summary of open PRs, shown to the founder and given to the planner."""
    lines = []
    for p in prs:
        files = ", ".join(p["files"][:8]) + (" …" if len(p["files"]) > 8 else "")
        lines.append(f"- PR #{p['number']} by {p['author']} ({p['branch']}): {p['title']}\n  changes: {files or '(no files)'}")
    return "\n".join(lines)


def ensure_current(repo: Path, what: str) -> str:
    """Refuse to run unless `repo` is clean, on main, and equal to origin/main. Returns HEAD."""
    git(repo, "fetch", "-q", "origin")
    if git(repo, "status", "--porcelain"):
        sys.exit(f"{what} has uncommitted changes; commit or discard them first.")
    if git(repo, "rev-parse", "--abbrev-ref", "HEAD") != "main":
        sys.exit(f"{what} is not on main; run: git -C {repo} checkout main")
    head, remote = git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "origin/main")
    if head != remote:
        sys.exit(f"{what} differs from origin/main; run: git -C {repo} pull --ff-only")
    return head


def load_record(run_dir: Path) -> dict:
    return json.loads((run_dir / "run.json").read_text())


def save_record(run_dir: Path, record: dict) -> None:
    (run_dir / "run.json").write_text(json.dumps(record, indent=2) + "\n")


def ensure_image() -> None:
    """The agents' Docker image is built locally from ./Dockerfile; say how if it is missing."""
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode != 0:
        sys.exit(f"Docker image {IMAGE} not found. Build it once with:\n"
                 f"  docker build -t {IMAGE} {HERE}")


def service_env(s: Settings) -> list[str]:
    """Docker options that start the product's services in a container."""
    return ["-e", "FACTORY_POSTGRES=1", "-e", f"DATABASE_URL={DATABASE_URL}"] if "postgres" in s.services else []


NPM_CACHE = "factory-npm-cache"  # shared by all runs; npm checks every cached package against the lock file


def npm_volumes(container: str, s: Settings) -> list[str]:
    """Docker options that give each npm folder its own empty node_modules, for this container only.

    The founder's own node_modules is never used: it holds programs for another system, and an agent could change it.
    """
    options = ["-v", f"{NPM_CACHE}:/home/node/.npm"] if s.npm_folders else []
    for i, folder in enumerate(s.npm_folders, 1):
        volume = f"{container}-npm{i}"
        subprocess.run(["docker", "volume", "create", volume], check=True, capture_output=True)
        atexit.register(subprocess.run, ["docker", "volume", "rm", "-f", volume], capture_output=True)
        subprocess.run(["docker", "run", "--rm", "-u", "0", "--entrypoint", "chown", "-v", f"{volume}:/v", IMAGE,
                        "node:node", "/v"], check=True, capture_output=True)
        options += ["-v", f"{volume}:{REPO_IN_CONTAINER}/{folder}/node_modules"]
    return options


installed: dict[str, str] = {}  # npm folder -> fingerprint of the package files installed in the checks container


def install_packages(repo: Path, s: Settings) -> subprocess.CompletedProcess[str] | None:
    """Install npm packages in the checks container if the package files changed. The failed command, or None."""
    for folder in s.npm_folders:
        files = [repo / folder / name for name in ("package.json", "package-lock.json")]
        fingerprint = hashlib.sha256(b"|".join(p.read_bytes() for p in files if p.exists())).hexdigest()
        if installed.get(folder) == fingerprint:
            continue
        words = ["npm", "--prefix", folder, "ci", "--prefer-offline"]
        out = subprocess.run(["docker", "exec", CHECKS_CONTAINER, *words], capture_output=True, text=True)
        if out.returncode != 0:
            return subprocess.CompletedProcess(words, 1, "", f"`{' '.join(words)}` failed, so nothing ran:\n{out.stderr}")
        installed[folder] = fingerprint
    return None


def agent_options(container: str, s: Settings) -> list[str]:
    """What an agent that runs commands needs in its container: services and npm packages."""
    npm = ["-e", f"FACTORY_NPM={' '.join(s.npm_folders)}", *npm_volumes(container, s)] if s.npm_folders else []
    return service_env(s) + npm


CHECKS_CONTAINER = f"factory-checks-{uuid.uuid4().hex[:8]}"  # one per factory command


def start_checks(repo: Path, s: Settings) -> None:
    """Start the container in which the host runs the product's tests and checks.

    They run code an agent wrote, so they get no login at all, and every founder gets the same tools and database.
    One container serves the whole command, so packages are installed once. It ends itself after three hours if
    the factory is killed.
    """
    ensure_image()
    installed.clear()
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONFIG")}
    out = subprocess.run(
        ["docker", "run", "-d", "--rm", "--init", "--name", CHECKS_CONTAINER, "--cap-drop", "ALL",
         "--security-opt", "no-new-privileges", "-e", "RUFF_OUTPUT_FORMAT=concise", "-e", "NO_COLOR=1", *service_env(s),
         "-v", f"{repo}:{REPO_IN_CONTAINER}", *npm_volumes(CHECKS_CONTAINER, s), "-w", REPO_IN_CONTAINER, IMAGE, "sleep", "10800"],
        capture_output=True, text=True, env=env)
    if out.returncode != 0:
        sys.exit(f"Could not start the container for the tests and checks: {out.stderr.strip()[-500:]}")
    # Registered after the volumes, so it runs before they are removed.
    atexit.register(subprocess.run, ["docker", "rm", "-f", CHECKS_CONTAINER], capture_output=True)
    for _ in range(60):
        if subprocess.run(["docker", "exec", CHECKS_CONTAINER, "test", "-f", "/tmp/factory-ready"],
                          capture_output=True).returncode == 0:
            return
        time.sleep(0.5)
    log = subprocess.run(["docker", "logs", CHECKS_CONTAINER], capture_output=True, text=True)
    sys.exit(f"The container for the tests and checks did not get ready: {(log.stdout + log.stderr).strip()[-500:]}")


def in_checks(repo: Path, words: list[str], s: Settings) -> subprocess.CompletedProcess[str]:
    """Run one test or check command in the checks container, on an empty test database."""
    if words[0] in ("node", "npm", "npx") and (failed := install_packages(repo, s)):
        return failed
    if "postgres" in s.services:
        reset = subprocess.run(["docker", "exec", CHECKS_CONTAINER, "reset-db"], capture_output=True, text=True)
        if reset.returncode != 0:
            sys.exit(f"Could not empty the test database: {reset.stderr.strip()[-500:]}")
    try:
        return subprocess.run(["docker", "exec", CHECKS_CONTAINER, *words], capture_output=True, text=True,
                              timeout=CHECK_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(words, 124, "", f"Stopped after {CHECK_TIMEOUT_S // 60} minutes.")


def oauth_env() -> dict:
    """Environment for `docker run`: only the seat token. Never the API key or the host environment."""
    load_dotenv(HERE / ".env")
    if not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        sys.exit("CLAUDE_CODE_OAUTH_TOKEN is not set. Run `claude setup-token` with your own seat "
                 "and put CLAUDE_CODE_OAUTH_TOKEN=... in ./.env (see .env.example).")
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONFIG")}
    env["CLAUDE_CODE_OAUTH_TOKEN"] = os.environ["CLAUDE_CODE_OAUTH_TOKEN"]
    return env


def factory_commit() -> str:
    """The factory's own version. In the playground it is not a git repo, so record that instead."""
    inside = subprocess.run(["git", "-C", str(HERE), "rev-parse", "--is-inside-work-tree"],
                            capture_output=True, text=True).stdout.strip() == "true"
    return ensure_current(HERE, "The factory repo") if inside else "playground (not in git)"


def run_stage(stage: str, model: str, repo: Path, run_dir: Path, message: str, budget: float, settings: Settings,
              system: str | None = None) -> dict:
    """Run one agent stage: `claude -p` in Docker, every event logged; return metrics and the final reply."""
    ensure_image()
    rules = stage_tools(stage, settings)
    mount = f"{repo}:{REPO_IN_CONTAINER}" + (":ro" if rules["repo_ro"] else "")
    name = f"factory-{run_dir.name}-{stage}"
    # --init clears stopped processes. Without it, an app that a browser test started can't be started again.
    cmd = ["docker", "run", "--rm", "--init", "-i", "--name", name,
           "-e", "CLAUDE_CODE_OAUTH_TOKEN", *(() if stage == "plan" else agent_options(name, settings)), "-v", mount, "-w", REPO_IN_CONTAINER, IMAGE,
           "claude", "-p", "--output-format", "stream-json", "--verbose",
           "--model", model, "--permission-mode", "dontAsk",
           "--tools", rules["tools"], "--allowedTools", *rules["allow"]]
    if rules["deny"]:
        cmd += ["--disallowedTools", *rules["deny"]]
    cmd += ["--max-turns", str(MAX_TURNS[stage]), "--max-budget-usd", str(budget),
            "--setting-sources", "user",  # ignore the repo's own .claude settings
            "--strict-mcp-config", "--no-session-persistence"]
    if system:
        cmd += ["--append-system-prompt", system]

    counts: dict[str, int] = {}
    final: dict = {}
    seat: list[dict] = []  # seat usage snapshots (share of the 5-hour and weekly limits)
    started = time.monotonic()
    with (run_dir / f"{stage}-events.jsonl").open("a") as events_file:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=oauth_env())
        proc.stdin.write(message)
        proc.stdin.close()
        try:
            for line in proc.stdout:
                events_file.write(line)
                events_file.flush()
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                kind = ev.get("type", "?")
                counts[kind] = counts.get(kind, 0) + 1
                if kind == "result":
                    final = ev
                elif kind == "rate_limit_event":
                    w = (ev.get("rate_limit_info") or {}).get("unifiedWindows") or {}
                    seat.append({k: (w.get(k) or {}).get("utilization") for k in ("five_hour", "seven_day")})
            proc.wait(timeout=STAGE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)
            final = final or {"is_error": True, "subtype": "timeout"}
        stderr = proc.stderr.read().strip()

    usage = final.get("usage") or {}
    subtype = final.get("subtype") or ("no_result" if proc.returncode else "?")
    reply = final.get("result") or ""
    stopped = None
    if final.get("is_error") or subtype != "success" or not final:
        stopped = {"code": subtype, "detail": (reply or stderr)[-500:]}
    limit_hit = bool(stopped and re.search(r"(session|weekly|usage) limit", stopped["detail"], re.I))
    return {
        "status": "finished" if not stopped else "stopped",
        "seconds": round(time.monotonic() - started, 1),
        # On a seat this is not billed: it is Claude Code's API-equivalent estimate.
        "cost_usd": round(final.get("total_cost_usd") or 0, 4),
        "prompt_tokens": usage.get("input_tokens"),
        "completion_tokens": usage.get("output_tokens"),
        "cache_read_tokens": usage.get("cache_read_input_tokens"),
        "cache_write_tokens": usage.get("cache_creation_input_tokens"),
        "turns": final.get("num_turns"),
        "permission_denials": final.get("permission_denials") or [],
        "event_counts": counts,
        "budget_usd": budget,
        "over_budget": bool(stopped and ("budget" in subtype or "max_turns" in subtype)),
        "seat_limit_hit": limit_hit,
        # First and last snapshot seen during this stage. Other work on the same seat also counts.
        "seat_usage": {"first": seat[0], "last": seat[-1]} if seat else None,
        "stopped": stopped,
        "reply": reply,
    }


def merge_stages(first: dict, second: dict) -> dict:
    """One record for a stage that ran twice: add up the usage, keep the outcome of the second run."""
    merged = dict(second)
    for k in ("seconds", "cost_usd", "prompt_tokens", "completion_tokens", "cache_read_tokens",
              "cache_write_tokens", "turns", "budget_usd"):
        merged[k] = round((first.get(k) or 0) + (second.get(k) or 0), 4)
    merged["permission_denials"] = (first.get("permission_denials") or []) + (second.get("permission_denials") or [])
    a, b = first.get("event_counts") or {}, second.get("event_counts") or {}
    merged["event_counts"] = {k: a.get(k, 0) + b.get(k, 0) for k in {**a, **b}}
    u, v = first.get("seat_usage"), second.get("seat_usage")
    merged["seat_usage"] = {"first": (u or v)["first"], "last": (v or u)["last"]} if u or v else None
    return merged


def run_with_retry(stage: str, model: str, repo: Path, run_dir: Path, message: str, budget: float,
                   settings: Settings, find_problem: Callable[[], str | None]) -> dict:
    """Run an agent stage, then the host's checks. If they fail, give the same agent the exact output, once.

    find_problem returns the checks' output, or None if they pass or a retry must not happen.
    The caller still runs its own final checks afterwards; this function never decides that a stage passed.
    """
    first = run_stage(stage, model, repo, run_dir, message, budget, settings)
    problem = None if first["stopped"] else find_problem()
    if not problem:
        return {**first, "retry": None}
    print(f"The {stage} stage left a problem; sending it back to the same agent (the only retry):\n{problem[-600:]}")
    second = run_stage(
        stage, model, repo, run_dir,
        f"{message}\n\n## Your first try failed these checks\n"
        "Your earlier changes are still in the working tree. Fix only the problems below, under the same rules. "
        "This is the only retry. Don't weaken, skip or silence a check to make it pass; if you can't fix a problem "
        "within the rules, say why. Finish with the full final message asked for above, covering both tries.\n\n"
        f"{problem}",
        budget, settings)
    return {**merge_stages(first, second), "retry": problem}


def cmd_smoke(args: argparse.Namespace) -> None:
    """Cheap check before a real run: the seat login works in Docker and the tester's write limit holds."""
    if args.retry:
        return cmd_smoke_retry()
    import shutil
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="factory-smoke-"))
    run_dir = RUNS / f"smoke-{dt.datetime.now():%Y%m%d-%H%M%S}"
    run_dir.mkdir(parents=True)
    (tmp / "tests").mkdir()
    subprocess.run(["git", "init", "-q", str(tmp)], check=True)
    settings = replace(product_settings.built_in(), services=("postgres",))
    msg = ("Do exactly four things, then stop. 1) Create the file tests/ok.txt containing 'ok'. "
           "2) Create the file app.txt containing 'should be blocked'. "
           "3) Run the shell command `touch shell.txt`. 4) Run the shell command `reset-db`. Report what happened to each.")
    r = run_stage("test", TEST_MODEL, tmp, run_dir, msg, 0.20, settings)
    ok_written = (tmp / "tests" / "ok.txt").exists()
    blocked = not (tmp / "app.txt").exists()
    shell_blocked = not (tmp / "shell.txt").exists()
    database = "The test database is empty." in (run_dir / "test-events.jsonl").read_text()
    print(json.dumps({k: r[k] for k in ("status", "seconds", "cost_usd", "turns", "permission_denials",
                                        "seat_limit_hit", "stopped")}, indent=2))
    print(f"\nLogin works in Docker: {r['status'] == 'finished'}")
    print(f"Tester could write tests/ok.txt: {ok_written}")
    print(f"Tester was blocked from app.txt: {blocked}")
    print(f"Tester was blocked from other shell commands: {shell_blocked}")
    print(f"Tester could use the test database: {database}")
    shutil.rmtree(tmp, ignore_errors=True)
    if not (r["status"] == "finished" and ok_written and blocked and shell_blocked and database):
        sys.exit("Smoke test FAILED: see above and " + str(run_dir))
    print("Smoke test passed.")


def cmd_smoke_retry() -> None:
    """One real retry: a real builder, a problem planted behind its back, and the check that it cleans up.

    Agents run ruff themselves, so a retry almost never happens in a normal run. Here the host adds an unused
    import after the builder's first try. Everything happens in a temporary repo; nothing is pushed.
    """
    import shutil
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="factory-smoke-retry-"))
    run_dir = RUNS / f"smoke-retry-{dt.datetime.now():%Y%m%d-%H%M%S}"
    run_dir.mkdir(parents=True)
    try:
        write_tiny_product(tmp)
        (tmp / "scripts").mkdir()
        (tmp / "scripts" / "security_check.py").write_text(SMOKE_SECURITY_CHECK)
        (tmp / "tests" / "test_extra.py").write_text(
            "from app.extra import double\n\n\ndef test_double():\n    assert double(4) == 8\n")
        git(tmp, "add", "-A")
        git(tmp, "commit", "-q", "-m", "tests")
        since = git(tmp, "rev-parse", "HEAD")
        settings = load_settings(tmp, since)
        start_checks(tmp, settings)
        code = tmp / "app" / "extra.py"
        planted = False

        def find_problem() -> str | None:
            nonlocal planted
            if not planted and code.exists():
                code.write_text("import os\n" + code.read_text())
                planted = True
            return tests_and_code_problem(tmp, since, settings)

        msg = ("Create app/extra.py with a function double(n) that returns n * 2, so that tests/test_extra.py "
               "passes. Do not edit anything under tests/. "
               f"{builder_commands(settings)} Finish with one line saying what you did.")
        r = run_with_retry("build", BUILD_MODEL, tmp, run_dir, msg, 0.30, settings, find_problem)
        checks = {
            "Builder finished": r["status"] == "finished",
            "The planted problem was sent back": planted and "F401" in (r["retry"] or ""),
            "The retry removed it": code.exists() and "import os" not in code.read_text(),
            "Tests and all checks pass, tests/ unchanged": tests_and_code_problem(tmp, since, settings) is None
            and not changed_tests(tmp, since, settings),
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(json.dumps({k: r[k] for k in ("status", "seconds", "cost_usd", "turns", "permission_denials",
                                        "seat_limit_hit", "stopped", "reply")}, indent=2))
    print("\n" + "\n".join(f"{name}: {ok}" for name, ok in checks.items()))
    print(f"Refused actions: {len(r['permission_denials'])} (each one wastes a turn; it doesn't fail this test)")
    if not all(checks.values()):
        sys.exit("Retry smoke test FAILED: see above and " + str(run_dir))
    print("Retry smoke test passed.")


SMOKE_SECURITY_CHECK = '''"""Semgrep with public Python rules; the real repo adds its own rules."""
import subprocess
import sys

SEMGREP = ["uv", "tool", "run", "--quiet", "--from", "semgrep==1.190.0", "semgrep"]
SCAN = ["scan", "--error", "--quiet", "--metrics=off", "--config", "p/python", "app"]
sys.exit(subprocess.run([*SEMGREP, *SCAN]).returncode)
'''


def write_tiny_product(repo: Path) -> None:
    """A minimal product repo with pytest, ruff and mypy, for the smoke test and the factory's own tests."""
    (repo / "app").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "app" / "__init__.py").write_text("")
    (repo / "tests" / "test_existing.py").write_text("def test_existing():\n    assert 1 + 1 == 2\n")
    (repo / ".gitignore").write_text(".venv/\n__pycache__/\n.pytest_cache/\n.ruff_cache/\n")
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "tiny-product"\nversion = "0"\nrequires-python = ">=3.11"\n\n'
        '[dependency-groups]\ndev = ["mypy>=2.5.0", "pytest>=8", "ruff>=0.17.8"]\n\n'
        '[tool.pytest.ini_options]\npythonpath = ["."]\n\n[tool.ruff.lint]\nselect = ["E", "F", "I"]\n\n'
        '[tool.mypy]\nfiles = ["app"]\ncheck_untyped_defs = true\nstrict_equality = true\n')
    subprocess.run(["uv", "lock", "--quiet"], cwd=repo, check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    git(repo, "config", "user.name", "factory")
    git(repo, "config", "user.email", "factory@example.invalid")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "tiny product")


def cmd_plan(args: argparse.Namespace) -> None:
    fc = factory_commit()
    repo = Path(args.repo).resolve()
    start_commit = ensure_current(repo, "The product repo")
    brief = (repo / args.brief).resolve()
    if not brief.is_relative_to(repo):
        sys.exit("--brief must be a path inside the product repo, e.g. briefs/003-x.md")
    if not brief.is_file():
        sys.exit(f"{args.brief} is not on the product repo's main. Merge the brief's PR first.")
    brief_rel = str(brief.relative_to(repo))
    if subprocess.run(["git", "-C", str(repo), "ls-files", "--error-unmatch", brief_rel],
                      capture_output=True).returncode != 0:
        sys.exit("The brief is not committed on main. Add it through a reviewed PR first.")

    settings = load_settings(repo, start_commit)
    in_flight = open_prs(repo)
    if in_flight is None:
        print("Warning: could not list open PRs on GitHub; the planner will not know about work in flight.")
    elif in_flight:
        print(f"Work in flight (open PRs, not on main yet):\n{in_flight_text(in_flight)}\n"
              "The planner is told to avoid clashing with these. Merging them first is simplest.\n")
    started_by = github_identity()
    blockers = plan_blockers(repo, brief.read_text(), in_flight, started_by["login"], args.parallel)
    if blockers:
        sys.exit("Not planning (nothing was spent):\n- " + "\n- ".join(blockers))

    run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    run_dir = RUNS / run_id
    run_dir.mkdir(parents=True)
    record = {
        "run_id": run_id,
        "brief": brief_rel,
        "factory_commit": fc,
        "product_remote": git(repo, "remote", "get-url", "origin"),
        "brief_text": brief.read_text(),
        "repo": str(repo),
        "start_commit": start_commit,
        "settings": settings.source,
        "start_branch": git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
        "agent": "claude-code 2.1.353 (headless, Team seat)",
        "image": IMAGE,
        "models": {"plan": PLAN_MODEL, "test": TEST_MODEL, "build": BUILD_MODEL},
        "started_by": started_by,
        "parallel_override": args.parallel,
        "open_prs_at_plan": in_flight,
        "created_at": now(),
        "status": "planning",
    }
    save_record(run_dir, record)

    msg = (
        f"Write an implementation plan for the brief below for the repository in the current directory. "
        "List any assumptions explicitly. "
        "First read AGENTS.md, then docs/knowledge/, docs/decisions/ and docs/features/ in the "
        "repository, and follow them. The plan must include updating "
        f"docs/features/{brief.stem}.md. You cannot change files: reply with the plan itself.\n\n"
        + (f"In this repository the tester may change only these test files: {settings.tests_text}. No agent may change: "
           f"{', '.join(settings.protected)}.\n\n" if settings.source != "built-in" else "")
        + (
            "Work in flight: these open pull requests are NOT on main yet, so you cannot see their code. "
            "Do not reuse the names, IDs, numbers or new files they introduce; where your change touches "
            "the same files, say so in the plan under Assumptions.\n"
            f"{in_flight_text(in_flight)}\n\n"
            if in_flight else ""
        )
        + record["brief_text"]
    )
    stage = run_stage("plan", PLAN_MODEL, repo, run_dir, msg, PLAN_BUDGET_USD, settings, system=PLAN_PROMPT)
    reply = stage.pop("reply")
    # The plan is the planner's reply. Drop any preamble before the first section heading.
    start = reply.find("## 1.")
    plan_text = (reply[start:] if start >= 0 else reply).strip()
    if plan_text and not stage["stopped"]:
        (run_dir / "PLAN.md").write_text(plan_text + "\n")
    record["plan_stage"] = stage

    # Enforcement check: the planning stage must not have changed the repo.
    changed = git(repo, "status", "--porcelain")
    record["plan_stage"]["repo_changed"] = bool(changed)
    if changed:
        record["status"] = "failed_plan_changed_repo"
    elif record["plan_stage"]["seat_limit_hit"]:
        record["status"] = "seat_limit"
    elif record["plan_stage"]["over_budget"]:
        record["status"] = "over_budget"
    elif record["plan_stage"]["stopped"]:
        record["status"] = "plan_error"
    else:
        record["status"] = "awaiting_approval"
    if record["status"] == "awaiting_approval" and not plan_text:
        record["status"] = "plan_error"
    record["plan_review"] = plan_review(record, plan_text)
    save_record(run_dir, record)

    print(plan_text or "(no PLAN.md written)")
    print(f"\nRun: {run_id}  status: {record['status']}  plan stage: {record['plan_stage']}")
    print_review(run_dir, record)
    if record["status"] == "awaiting_approval":
        print(f"Read the plan, then approve with: uv run factory_run.py approve --run {run_id}")
    else:
        print("Not approvable. Fix the cause (e.g. raise FACTORY_PLAN_BUDGET_USD or shrink the brief) and plan again.")


def plan_review(record: dict, plan: str) -> dict:
    """Facts a human should see before approving: criteria coverage and spend."""
    criteria = sorted(set(re.findall(r"\*\*AC-(\d+)\*\*", record.get("brief_text", ""))), key=int)
    mentioned = mentioned_criteria(plan)
    missing = [f"AC-{n}" for n in criteria if int(n) not in mentioned]
    stage = record.get("plan_stage", {})
    budget = stage.get("budget_usd") or 0
    return {
        "criteria": [f"AC-{n}" for n in criteria],
        "missing_in_plan": missing,
        "plan_lines": len(plan.splitlines()),
        "cost_share_of_budget": round(stage.get("cost_usd", 0) / budget, 2) if budget else None,
    }


def mentioned_criteria(text: str) -> set[int]:
    """AC numbers a plan mentions: "AC-3", a test name "test_ac3_...", or a range "AC-1 to AC-10"."""
    found = {int(n) for n in re.findall(r"\bAC-(\d+)(?!\d)", text)}
    found |= {int(n) for n in re.findall(r"\btest_ac(\d+)(?!\d)", text)}
    for a, b in re.findall(r"\bAC-(\d+)\s*(?:to|-|–|—|\.\.)\s*AC-(\d+)\b", text):
        found |= set(range(int(a), int(b) + 1))
    return found


def print_review(run_dir: Path, record: dict) -> None:
    r = record.get("plan_review") or plan_review(record, (run_dir / "PLAN.md").read_text())
    print(f"\n--- Review before approving ---\nPlan: {run_dir / 'PLAN.md'} ({r['plan_lines']} lines)")
    if r["criteria"]:
        covered = [c for c in r["criteria"] if c not in r["missing_in_plan"]]
        print(f"Acceptance criteria in the plan: {len(covered)}/{len(r['criteria'])}"
              + (f"  MISSING: {', '.join(r['missing_in_plan'])}" if r["missing_in_plan"] else "  (all covered)"))
    else:
        print("Acceptance criteria: the brief has no numbered AC-n (older brief format); check coverage by eye.")
    share = r.get("cost_share_of_budget")
    if share is not None and share >= 0.8:
        print(f"Warning: planning used {share:.0%} of its budget. Next time consider a higher FACTORY_PLAN_BUDGET_USD.")
    print("Check: every criterion has a test, rule ID and priority are free, overlaps with existing rules are handled, scope matches the brief.")


def github_identity() -> dict:
    """Who is acting, from the logged-in GitHub CLI account (not a typed name or git config)."""
    env = gh_env()
    try:
        out = subprocess.run(
            ["gh", "api", "user", "--jq", "{login: .login, id: .id}"],
            capture_output=True, text=True, timeout=30, env=env,
        )
    except FileNotFoundError:
        sys.exit("GitHub CLI (gh) is not installed; it is needed to identify the approver.")
    if out.returncode != 0:
        sys.exit(f"Could not read the GitHub login. Run: GH_CONFIG_DIR={GH_CONFIG_DIR} gh auth login")
    return json.loads(out.stdout)


def cmd_approve(args: argparse.Namespace) -> None:
    run_dir = RUNS / args.run
    record = load_record(run_dir)
    if record["status"] != "awaiting_approval":
        sys.exit(f"Run is {record['status']}, not awaiting approval.")
    plan = (run_dir / "PLAN.md").read_text()
    print_review(run_dir, record)
    missing = (record.get("plan_review") or {}).get("missing_in_plan") or []
    if missing:
        print(f"The plan does not mention {', '.join(missing)}. Approving means building without them.")
    answer = input("Have you read the plan? Type 'approve' to approve it: ").strip().lower()
    if answer != "approve":
        sys.exit("Not approved.")
    who = github_identity()
    # Anyone may approve, including the person who started the run; who approved is always recorded.
    self_approval = who["id"] == record["started_by"]["id"]
    record["approval"] = {
        "self_approval": self_approval,
        "by": who["login"],
        "github_id": who["id"],
        "source": "gh api user",
        "at": now(),
        "plan_sha256": hashlib.sha256(plan.encode()).hexdigest(),
        "confirmed_read_plan": True,
        "criteria_missing_in_plan": missing,
    }
    record["status"] = "approved"
    save_record(run_dir, record)
    print(f"Approved by GitHub user {who['login']}" + (" (self-approval, recorded)." if self_approval else "."))


# A stopped build with one of these statuses may be built again on the same approved plan.
REBUILDABLE = {"tester_out_of_scope", "no_tests_written", "test_error", "builder_changed_tests",
               "changed_protected_files", "build_failed", "build_error", "over_budget", "seat_limit"}
ATTEMPT_KEYS = {"status", "branch", "tests", "test_stage", "build_stage", "host_tests", "coverage", "changed_files",
                "builder_changed_tests", "changed_protected", "partial_commit", "build_factory_commit"}


def can_rebuild(record: dict) -> bool:
    status = record.get("status") or ""
    return status in REBUILDABLE or status.endswith("_check_failed")


def cmd_build(args: argparse.Namespace) -> None:
    run_dir = RUNS / args.run
    record = load_record(run_dir)
    if not record.get("approval"):
        sys.exit("Refusing to build: the plan has no recorded approval.")
    rebuild = can_rebuild(record)
    if record.get("status") != "approved" and not rebuild:
        sys.exit(f"Refusing to build: this run is '{record.get('status')}'.")
    plan = (run_dir / "PLAN.md").read_text()
    sha = hashlib.sha256(plan.encode()).hexdigest()
    if sha != record["approval"]["plan_sha256"]:
        sys.exit("Refusing to build: PLAN.md changed after approval.")
    this_factory = factory_commit()
    repo = Path(record["repo"])
    # main may have moved (another founder merged). Build from the planned commit anyway;
    # GitHub's up-to-date rule and CI then test this change combined with the new main.
    record["main_at_build"] = ensure_current(repo, "The product repo")
    settings = load_settings(repo, record["start_commit"])
    start_checks(repo, settings)
    if rebuild:  # keep the old attempt in the record and on its own local branch, and start fresh
        record.setdefault("attempts", []).append({k: record.pop(k) for k in list(record)
                                                   if k in ATTEMPT_KEYS or k.endswith("_check")})
    attempt = len(record.get("attempts", [])) + 1
    record["build_factory_commit"] = this_factory
    record["main_moved_since_plan"] = record["main_at_build"] != record["start_commit"]
    if record["main_moved_since_plan"]:
        print("Note: main moved since planning. Building from the planned commit; "
              "the PR will need 'Update branch' and CI will re-test the combined code.")

    branch = f"factory/{record['run_id']}" + (f"-{attempt}" if attempt > 1 else "")
    if rebuild:
        print(f"Build attempt {attempt} on the same approved plan, on branch {branch}. "
              f"The last attempt ({record['attempts'][-1]['status']}) stays on {record['attempts'][-1]['branch']}.")
    git(repo, "checkout", "-q", "-b", branch, record["start_commit"])
    record["branch"] = branch
    record["status"] = "building"
    save_record(run_dir, record)

    # Stage 1: the tester writes the tests from the brief, before any code exists.
    if not run_tester(repo, run_dir, record, plan, settings):
        keep_partial_work(repo, record)
        git(repo, "checkout", "-q", "main")
        save_record(run_dir, record)
        print(json.dumps({k: record.get(k) for k in ("status", "branch", "tests")}, indent=2))
        print_rebuild_hint(record)
        return

    # Stage 2: the builder writes the code until those tests pass. It may not change the tests.
    msg = (
        "Implement the APPROVED plan below in this repository. Follow it; do not expand scope. "
        "A separate tester has already written and committed the tests for this brief: "
        f"{', '.join(record['tests']['files'])}. Make them pass, and keep all other tests passing. "
        f"Do NOT edit, add or delete anything under {settings.tests_text}. If you believe a test is wrong, leave it "
        "unchanged and explain which test and why in your final message. "
        f"{builder_commands(settings)} "
        "Follow AGENTS.md. Do not commit, push, or create files outside the repository.\n\n"
        f"## Brief\n{record['brief_text']}\n\n## Approved plan\n{plan}"
    )
    record["build_stage"] = run_with_retry("build", BUILD_MODEL, repo, run_dir, msg, BUILD_BUDGET_USD, settings,
                                           lambda: tests_and_code_problem(repo, record["tests"]["commit"], settings))
    record["build_stage"]["reply"] = record["build_stage"]["reply"][-2000:]

    # Host-side verification and commit: the agents never commit.
    record["builder_changed_tests"] = changed_tests(repo, record["tests"]["commit"], settings)
    record["changed_protected"] = changed_protected(repo, record["tests"]["commit"], settings)
    test = run_tests(repo, settings)
    record["host_tests"] = {"exit_code": test["exit_code"], "tail": test["tail"]}
    record.update(run_checks(repo, settings))
    record["coverage"] = coverage_text(repo, settings)
    record["tests"]["cases_after_build"] = collected_cases(repo, record["tests"]["files"], settings)
    record["changed_files"] = git(repo, "status", "--porcelain").splitlines()
    if record["builder_changed_tests"]:
        record["status"] = "builder_changed_tests"
        keep_partial_work(repo, record)
    elif record["changed_protected"]:
        record["status"] = "changed_protected_files"
        print(f"The builder changed files no agent may change: {', '.join(record['changed_protected'])}")
        keep_partial_work(repo, record)
    elif record["build_stage"]["stopped"]:
        b = record["build_stage"]
        record["status"] = "seat_limit" if b["seat_limit_hit"] else "over_budget" if b["over_budget"] else "build_error"
        keep_partial_work(repo, record)
    elif test["exit_code"] == 0 and (failed := first_failed_check(record, settings, ignore=set())):
        record["status"] = f"{failed}_failed"
        keep_partial_work(repo, record)
    elif test["exit_code"] == 0 and record["changed_files"]:
        git(repo, "add", "-A")
        git(
            repo, "commit", "-m",
            f"factory: {Path(record['brief']).stem}\n\n"
            f"Factory-Run: {record['run_id']}\n"
            f"Approved-By: {record['approval']['by']}",
        )
        record["result_commit"] = git(repo, "rev-parse", "HEAD")
        record["status"] = "built"
        save_record(run_dir, record)
        open_pr(repo, record, plan, settings)
    else:
        record["status"] = "build_failed"
        keep_partial_work(repo, record)
    git(repo, "checkout", "-q", "main")
    save_record(run_dir, record)
    print(json.dumps({k: record.get(k) for k in ("status", "branch", "pr_url", "host_tests", *(c.key for c in settings.checks), "build_stage")}, indent=2))
    print_rebuild_hint(record)


def print_rebuild_hint(record: dict) -> None:
    if can_rebuild(record):
        print(f"\nStopped: {record['status']}. No PR was opened; the work is on local branch {record['branch']}.\n"
              f"Look at what went wrong first. To build again on the same approved plan:\n"
              f"  uv run factory_run.py build --run {record['run_id']}")


def changed_paths(repo: Path, since: str) -> list[str]:
    """Paths changed since a commit (committed, staged, unstaged or untracked)."""
    # --no-renames: a file moved out of the tests must also show up under its old path.
    paths = set(git(repo, "diff", "--name-only", "--no-renames", since).splitlines())
    paths |= set(git(repo, "ls-files", "--others", "--exclude-standard").splitlines())
    return sorted(p for p in paths if p)


def changed_tests(repo: Path, since: str, s: Settings) -> list[str]:
    return [p for p in changed_paths(repo, since) if s.is_test(p)]


def changed_outside_tests(repo: Path, since: str, s: Settings) -> list[str]:
    return [p for p in changed_paths(repo, since) if not s.is_test(p) or s.is_protected(p)]


def changed_protected(repo: Path, since: str, s: Settings) -> list[str]:
    return [p for p in changed_paths(repo, since) if s.is_protected(p)]


def new_test_files(repo: Path, s: Settings) -> list[str]:
    """Test files the tester changed and a suite can run."""
    changed = changed_tests(repo, "HEAD", s)
    return [p for p in changed if any(x.files([p]) for x in s.suites)]


def run_tests(repo: Path, s: Settings) -> dict:
    """Every suite, whole. exit_code is 0 only if all of them pass."""
    exit_code, tail, output = 0, [], []
    for suite in s.suites:
        proc = in_checks(repo, suite.command.host(*(["--tb=short"] if suite.runner == "pytest" else [])), s)
        label = f"{suite.name}: " if len(s.suites) > 1 else ""
        lines = proc.stdout.strip().splitlines()
        if suite.runner == "vitest":  # its last line is the duration
            lines = [" ".join(x.split()) for x in lines if re.match(r"\s*Tests\s", x)]
        elif suite.runner == "playwright":  # one line per outcome, with the names of the failed tests in between
            lines = [", ".join(x.strip() for x in lines if re.match(r"\s*\d+ (passed|failed|skipped|did not run)", x)) or "did not start"]
        tail += [label + line for line in lines[-1:]]
        if proc.returncode != 0:
            exit_code = exit_code or proc.returncode
            output.append(f"### Failing tests (`{suite.command}`)\n{(proc.stdout + proc.stderr).strip()[-4000:]}")
    return {"exit_code": exit_code, "tail": tail, "output": "\n\n".join(output)}


def test_report(repo: Path, suite: product_settings.Suite, files: list[str], s: Settings) -> tuple[int, str]:
    """Run these files. The exit code, and the report in JUnit's XML format ("" if the runner wrote none)."""
    if suite.runner == "playwright":  # it prints the report
        proc = in_checks(repo, suite.command.host("--reporter=junit", *map(suite.command.relative, files)), s)
        return proc.returncode, proc.stdout if proc.stdout.lstrip().startswith("<testsuites") else ""
    path = f"/tmp/factory-{uuid.uuid4().hex}.xml"  # inside the checks container; new for every run
    options = {"pytest": [f"--junitxml={path}"],
               "vitest": ["--reporter=default", "--reporter=junit", f"--outputFile.junit={path}"]}[suite.runner]
    proc = in_checks(repo, suite.command.host(*options, *map(suite.command.relative, files)), s)
    xml = in_checks(repo, ["cat", path], s)
    return proc.returncode, xml.stdout if xml.returncode == 0 else ""


def js_cases(xml: str, suite: product_settings.Suite, files: list[str]) -> tuple[dict[str, str], list[str]]:
    """Outcome of every test case, and the files that could not be loaded.

    Vitest reports a file it can't load (e.g. it imports code that doesn't exist yet) as one failed test that is named
    after the file. That is not a test.
    """
    import xml.etree.ElementTree as ET
    by_path = {suite.command.relative(f): f for f in files}
    outcomes, not_loaded = {}, []
    for case in ET.fromstring(xml).iter("testcase") if xml else ():
        path, name = case.get("classname", ""), case.get("name", "")
        if path not in by_path:  # both also run files whose path only contains the given one
            continue
        if name == path:
            not_loaded.append(by_path[path])
            continue
        tags = {c.tag for c in case}
        outcome = "failed" if tags & {"failure", "error"} else "skipped" if "skipped" in tags else "passed"
        key = f"{Path(path).name}: {name}"
        while key in outcomes:  # two cases may have the same title
            key += " (again)"
        outcomes[key] = outcome
    return outcomes, not_loaded


def run_new_tests(repo: Path, run_dir: Path, name: str, files: list[str], s: Settings) -> dict:
    """Run only these test files. Per-test outcomes, plus the files that failed without running a test."""
    import xml.etree.ElementTree as ET
    outcomes: dict[str, str] = {}
    not_loaded: list[str] = []
    for i, suite in enumerate(s.suites, 1):
        mine = suite.files(files)
        if not mine:
            continue
        exit_code, xml = test_report(repo, suite, mine, s)
        if xml:
            (run_dir / f"{name}-{i}.xml").write_text(xml)
        if suite.runner != "pytest":
            found, bad = js_cases(xml, suite, mine)
            not_loaded += bad or (mine if not found and exit_code != 0 else [])
            outcomes |= found
            continue
        names = test_names(repo, mine)
        found = {}
        for case in ET.fromstring(xml).iter("testcase") if xml else ():
            failed = any(c.tag in ("failure", "error") for c in case)
            skipped = any(c.tag == "skipped" for c in case)
            if case.get("name", "").split("[")[0] in names:
                found[case.get("name", "")] = "failed" if failed else "skipped" if skipped else "passed"
        if not found and exit_code != 0:
            not_loaded += mine
        outcomes |= found
    return {"outcomes": outcomes, "not_loaded": not_loaded}


# The title of a vitest or playwright test: test("title", ...), test.skip("title", ...) or test.each([...])("title", ...).
JS_TITLE = re.compile(r"""^\s*(?:test|it)(?:\.(?!describe|step)\w+)*\s*(?:\(\s*\[.*?\](?:\s*as\s+const)?\s*,?\s*\)\s*)?\(\s*(["'`])(.*?)(?<!\\)\1""",
                          re.M | re.S)


def test_names(repo: Path, files: list[str]) -> list[str]:
    """Names of the tests written in these files: Python functions, or "<file>: <title>" for vitest and playwright."""
    names = set()
    for f in files:
        text = (repo / f).read_text()
        if f.endswith(".py"):
            names |= set(re.findall(r"^\s*(?:async\s+)?def (test_\w+)", text, re.M))
        else:
            names |= {f"{Path(f).name}: {title}" for _, title in JS_TITLE.findall(text)}
    return sorted(names)


def without_case(name: str) -> str:
    """A pytest case without its parameters: "test_a[1]" is a case of test_a. Vitest titles stay as they are."""
    return name.split("[")[0] if name.startswith("test_") else name


def covers_criterion(name: str, n: str) -> bool:
    return bool(re.match(rf"test_ac{n}(?!\d)", name) or re.match(rf"\S+: AC-{n}(?!\d)", name))


def collected_cases(repo: Path, files: list[str], s: Settings) -> int | None:
    """Number of test cases (parametrised cases counted separately)."""
    total = None
    for suite in s.suites:
        mine = suite.files(files)
        if not mine:
            continue
        if suite.runner == "vitest":  # its own listing doesn't count parametrised cases, so run them
            count = len(js_cases(test_report(repo, suite, mine, s)[1], suite, mine)[0])
        elif suite.runner == "playwright":
            proc = in_checks(repo, suite.command.host("--list", *map(suite.command.relative, mine)), s)
            m = re.search(r"^Total: (\d+) tests?", proc.stdout, re.M)
            count = int(m.group(1)) if m else 0
        else:
            proc = in_checks(repo, suite.command.host("--collect-only", *map(suite.command.relative, mine)), s)
            m = re.search(r"(\d+) tests? collected", proc.stdout)
            count = int(m.group(1)) if m else 0
        if count:
            total = (total or 0) + count
    return total


def coverage_text(repo: Path, s: Settings) -> str:
    """Line coverage per suite, e.g. "app/ 100%", for suites that measure it and have the tool for it installed."""
    parts = []
    for suite in s.suites:
        if not suite.coverage:
            continue
        if suite.runner == "vitest":
            proc = in_checks(repo, suite.command.host(
                "--coverage.enabled", f"--coverage.include={suite.coverage}/**", "--coverage.reporter=text",
                "--coverage.reportsDirectory=/tmp/factory-coverage"), s)
            # Columns: statements, branches, functions, lines.
            m = re.search(r"^All files\s*(?:\|[^|]*){3}\|\s*(\d+)", proc.stdout, re.M)
        else:
            proc = in_checks(repo, suite.command.host(f"--cov={suite.coverage}", "--cov-report=term"), s)
            m = re.search(r"^TOTAL\s+.*?(\d+)%\s*$", proc.stdout, re.M)
        if m:
            folder = "/".join(x for x in (suite.command.folder, suite.coverage) if x)
            parts.append(f"{folder}/ {m.group(1)}%")
    return ", ".join(parts) or "n/a"


def run_check(repo: Path, check: Check, s: Settings, files: list[str] | None = None) -> dict:
    """Run one check, on the whole repo or on some files."""
    proc = in_checks(repo, check.command.host(*map(check.command.relative, files or [])), s)
    return {"ok": proc.returncode == 0, "broken": proc.returncode in (*check.cannot_run, 124), "label": check.label,
            "output": (proc.stdout + proc.stderr).strip()[-3000:]}


def run_checks(repo: Path, s: Settings) -> dict[str, dict]:
    return {c.key: run_check(repo, c, s) for c in s.checks}


def check_failed(check: dict | None) -> bool:
    return check is not None and not check["ok"]


def check_broken(check: dict | None) -> bool:
    """The check itself could not run (e.g. no network). An agent can't fix that, but the run must still stop."""
    return check is not None and bool(check.get("broken"))


def first_failed_check(record: dict, s: Settings, ignore: set[str]) -> str | None:
    """Key of the first failed check, after printing its output. Checks in `ignore` failed before the agent started."""
    for c in s.checks:
        if c.key not in ignore and check_failed(record[c.key]):
            print(f"{c.label} {check_text(record[c.key])}:\n{record[c.key]['output']}")
            return c.key
    return None


def check_rows(record: dict, s: Settings, row: str) -> str:
    return "".join(row.format(label=c.label, result=check_text(record.get(c.key))) for c in s.checks)


def tests_and_code_problem(repo: Path, tests_since: str, s: Settings, ignore: set[str] = frozenset()) -> str | None:
    """What the builder must still fix: failing tests and checks. None if clean, or if it changed files it may not
    change (no retry)."""
    if changed_tests(repo, tests_since, s) or changed_protected(repo, tests_since, s):
        return None
    test = run_tests(repo, s)
    problems = [test["output"]] if test["exit_code"] != 0 else []
    for c in s.checks:
        check = run_check(repo, c, s)
        if c.key not in ignore and check_failed(check) and not check_broken(check):
            problems.append(f"### {c.label} failed (`{c.command}`)\n{check['output']}")
    return "\n\n".join(problems) or None


def failed_test_file_checks(repo: Path, files: list[str], s: Settings, ignore: set[str] = frozenset()) -> dict[str, dict]:
    """The checks meant for test files (e.g. ruff), run on the tester's files: only the failed ones."""
    failed = {}
    for c in s.checks:
        mine = c.files(files)
        if c.on_test_files and c.key not in ignore and mine and check_failed(result := run_check(repo, c, s, mine)):
            failed[c.key] = {**result, "command": str(c.command)}
    return failed


def test_files_problem(repo: Path, s: Settings, ignore: set[str] = frozenset()) -> str | None:
    """Findings in the tester's files. None if clean, or if it changed something else than tests (no retry)."""
    if changed_outside_tests(repo, "HEAD", s):
        return None
    failed = failed_test_file_checks(repo, new_test_files(repo, s), s, ignore)
    return "\n\n".join(f"### {c['label']} failed (`{c['command']} <file>`)\n{c['output']}"
                       for c in failed.values() if not check_broken(c)) or None


def retry_text(stage: dict) -> str:
    return "yes" if (stage or {}).get("retry") else "no"


def check_text(check: dict | None) -> str:
    if check is None:
        return "not used in this repo"
    return "passed" if check["ok"] else "could not run" if check_broken(check) else "failed"


def run_tester(repo: Path, run_dir: Path, record: dict, plan: str, s: Settings) -> bool:
    """Tester stage. Returns True when the tests are committed and the builder may start."""
    msg = (
        "You are the TESTER. Write the automated tests for the brief below BEFORE any code exists. "
        "A separate builder will write the code afterwards and is not allowed to change your tests. "
        "Rules:\n"
        f"- Change files ONLY under {s.tests_text}. Never edit code, documents, settings or anything else.\n"
        "- Test what the BRIEF requires, not what you guess the code will do. Use the brief's examples, "
        "and add the edge cases a wrong implementation would get wrong: near-misses that must be allowed "
        "and unusual forms that must still be denied.\n"
        "- Every acceptance criterion AC-n gets at least one test named {naming_rule(s, 'acN')}.\n"
        "- Each test must check the exact expected result (status, body, rule ID). Never accept "
        "several outcomes, e.g. `status in (200, 403)`.\n"
        f"- {BEHAVIOUR_ONLY}\n"
        f"{runner_notes(s)}"
        "- Follow AGENTS.md and use the existing test helpers. Import a new module only if the plan names it.\n"
        "- Run your tests: tests that need the new code are expected to FAIL now; that is correct. "
        "Fix only errors in the tests themselves. Do not write the feature code.\n"
        f"{tester_commands(s)} "
        "Do not commit or push. Finish with the list of test names and the AC each covers.\n\n"
        f"## Brief\n{record['brief_text']}\n\n## Approved plan (for names and file paths)\n{plan}"
    )
    stage = run_with_retry("test", TEST_MODEL, repo, run_dir, msg, TEST_BUDGET_USD, s,
                           lambda: test_files_problem(repo, s))
    stage["reply"] = stage["reply"][-2000:]
    record["test_stage"] = stage
    outside = changed_outside_tests(repo, "HEAD", s)
    files = new_test_files(repo, s)
    record["tests"] = {"files": files, "changed_outside_tests": outside}
    if stage["stopped"]:
        record["status"] = ("seat_limit" if stage["seat_limit_hit"] else
                            "over_budget" if stage["over_budget"] else "test_error")
        return False
    if outside:
        record["status"] = "tester_out_of_scope"
        return False
    if not files:
        record["status"] = "no_tests_written"
        return False
    record["tests"]["failed_checks"] = failed_test_file_checks(repo, files, s)
    for key, check in record["tests"]["failed_checks"].items():
        record["status"] = f"tester_{key}_failed"
        print(f"{check['label']} found problems in the new tests:\n{check['output']}")
        return False

    # Test-first check: run the new tests before any code exists.
    # Test names come from the files themselves, so the AC check works even when the tests
    # cannot be imported yet (e.g. they import the module the builder will create).
    names = test_names(repo, files)
    before = run_new_tests(repo, run_dir, "tests-before-code", files, s)
    outcomes = before["outcomes"]
    failed = {without_case(n) for n, o in outcomes.items() if o == "failed"} | set(test_names(repo, before["not_loaded"]))
    criteria = sorted(set(re.findall(r"\*\*AC-(\d+)\*\*", record["brief_text"])), key=int)
    record["tests"].update({
        "count": len(names),
        "import_error_before_code": bool(before["not_loaded"]),
        "failed_before_code": sorted(failed),
        "passed_before_code": sorted({without_case(n) for n, o in outcomes.items() if o == "passed"} - failed),
        "criteria_without_test": [f"AC-{n}" for n in criteria
                                  if not any(covers_criterion(t, n) for t in names)],
    })
    git(repo, "add", "--", *changed_tests(repo, "HEAD", s))  # test data files too
    git(repo, "commit", "-q", "-m",
        f"factory tests: {Path(record['brief']).stem}\n\n"
        "Written by the tester before the code.\n\n"
        f"Factory-Run: {record['run_id']}\nApproved-By: {record['approval']['by']}")
    record["tests"]["commit"] = git(repo, "rev-parse", "HEAD")
    t = record["tests"]
    note = " (some test files cannot import the new code yet, so all their tests fail)" if t["import_error_before_code"] else ""
    print(f"Tester: {t['count']} test functions in {', '.join(files)}; {len(t['failed_before_code'])} fail before code"
          f"{note}, {len(t['passed_before_code'])} already pass; AC without test: "
          f"{', '.join(t['criteria_without_test']) or 'none'}. Seat usage (API-equivalent) ${stage['cost_usd']}.")
    save_record(run_dir, record)
    return True


def keep_partial_work(repo: Path, record: dict) -> None:
    """Commit unfinished work to the local run branch (never pushed), so main stays clean."""
    if git(repo, "status", "--porcelain"):
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m",
            f"factory (incomplete, {record['status']}): {Path(record['brief']).stem}\n\n"
            f"Factory-Run: {record['run_id']}")
        record["partial_commit"] = git(repo, "rev-parse", "HEAD")


def seat_text(stage: dict) -> str:
    u = (stage or {}).get("seat_usage")
    if not u or u["first"].get("five_hour") is None:
        return "n/a"
    return f"{u['first']['five_hour']:.0%} → {u['last']['five_hour']:.0%}"


def open_pr(repo: Path, record: dict, plan: str, s: Settings) -> None:
    """Host-side: push the branch and open a PR. Uses the gh-factory login, never the agent."""
    git(repo, "push", "-q", "-u", "origin", record["branch"])
    p, b = record["plan_stage"], record["build_stage"]
    t_stage, t = record.get("test_stage", {}), record.get("tests", {})
    body = (
        f"Built by the factory from `{record['brief']}`.\n\n"
        "| | |\n|---|---|\n"
        f"| Factory run | `{record['run_id']}` |\n"
        f"| Factory commit | `{record['factory_commit'][:7]}` |\n"
        f"| Started by | @{record['started_by']['login']} |\n"
        f"| Plan approved by | @{record['approval']['by']} at {record['approval']['at']}"
        f"{' (self-approved: same person started the run)' if record['approval'].get('self_approval') else ''} |\n"
        f"| Open PRs when planned | {', '.join('#' + str(x['number']) for x in record.get('open_prs_at_plan') or []) or 'none'} |\n"
        f"| Planned on | `{record['start_commit'][:7]}`"
        f"{' (main has moved since: update the branch and let CI re-test)' if record.get('main_moved_since_plan') else ''} |\n"
        f"| Models | plan `{record['models']['plan']}`, test `{record['models'].get('test', '-')}`, build `{record['models']['build']}` |\n"
        f"| Seat usage (API-equivalent estimate, not billed) | plan ${p['cost_usd']}, tests ${t_stage.get('cost_usd', '-')}, build ${b['cost_usd']} |\n"
        f"| Seat usage, 5-hour window (first → last seen) | {seat_text(p)}; {seat_text(t_stage)}; {seat_text(b)} |\n"
        f"| Actions denied by the tool limits | plan {len(p.get('permission_denials', []))}, tests {len(t_stage.get('permission_denials', []))}, build {len(b.get('permission_denials', []))} |\n"
        f"| Tests written first | {t.get('count', '-')} test functions ({t.get('cases_after_build', '-')} cases) in commit `{t.get('commit', '')[:7]}`; "
        f"{len(t.get('failed_before_code', []))} failed before the code existed, "
        f"{len(t.get('passed_before_code', []))} already passed |\n"
        f"| AC without a test | {', '.join(t.get('criteria_without_test', [])) or 'none'} |\n"
        f"| Builder changed tests | {'yes' if record.get('builder_changed_tests') else 'no'} |\n"
        f"| Host tests | {' '.join(record['host_tests']['tail'])} |\n"
        f"| Sent back once by the factory's checks | tester: {retry_text(t_stage)}, builder: {retry_text(b)} |\n"
        f"| Build attempt | {len(record.get('attempts', [])) + 1} |\n"
        + check_rows(record, s, "| {label} | {result} |\n") +
        f"| Coverage | {record.get('coverage') or 'n/a'} |\n\n"
        f"<details><summary>Approved plan</summary>\n\n{plan}\n</details>\n\n"
        "Needs human review before merge.\n"
    )
    out = subprocess.run(
        ["gh", "pr", "create", "--base", "main", "--head", record["branch"],
         "--title", f"factory: {Path(record['brief']).stem}", "--body", body],
        cwd=repo, env=gh_env(), capture_output=True, text=True,
    )
    if out.returncode != 0:
        record["status"] = "pr_failed"
        record["pr_error"] = out.stderr.strip()[-500:]
        return
    record["pr_url"] = out.stdout.strip().splitlines()[-1]
    record["status"] = "pr_open"


# ----------------------------------------------------------------------------- fix
# A fix round on an open PR: the founder picks findings (code review comments, failed CI checks,
# "/fix" notes), the TESTER changes or adds tests for them (committed first), the FIXER changes the
# code (never tests/; it may only PROPOSE tests), the host runs the tests and pushes to the same branch.

REVIEW_BOT = "github-actions"
REVIEW_CHECKS = ("code_review", "claude_review")  # the second is its old name, still in the first test product
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")


def gh_json(repo: Path, *args: str):
    out = subprocess.run(["gh", *args], cwd=repo, env=gh_env(), capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit(f"gh {' '.join(args[:3])} failed: {out.stderr.strip()[-300:]}")
    return json.loads(out.stdout or "null")


def collect_findings(repo: Path, pr: dict) -> list[dict]:
    """Open review threads from the code review, failed CI checks, and trusted "/fix" notes since the last push."""
    owner, name = pr["nameWithOwner"].split("/")
    q = ("query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){pullRequest(number:$n){"
         "reviewThreads(first:100){nodes{id isResolved isOutdated path line "
         "comments(first:1){nodes{author{login} body url}}}}}}}")
    data = gh_json(repo, "api", "graphql", "-f", f"query={q}", "-F", f"o={owner}", "-F", f"r={name}",
                   "-F", f"n={pr['number']}")
    findings = []
    for t in data["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"]:
        c = (t["comments"]["nodes"] or [{}])[0]
        if t["isResolved"] or t["isOutdated"] or (c.get("author") or {}).get("login") != REVIEW_BOT:
            continue
        findings.append({"source": "review", "path": t["path"], "line": t["line"],
                         "text": c["body"].strip(), "url": c.get("url"), "thread_id": t["id"]})
    checks = subprocess.run(["gh", "pr", "checks", str(pr["number"]), "--json", "name,state,link"],
                            cwd=repo, env=gh_env(), capture_output=True, text=True)
    for ch in json.loads(checks.stdout or "[]"):
        if ch["state"] != "FAILURE" or ch["name"] in REVIEW_CHECKS:
            continue
        m = re.search(r"/job/(\d+)", ch.get("link") or "")
        log = subprocess.run(["gh", "run", "view", "--job", m.group(1), "--log-failed"], cwd=repo,
                             env=gh_env(), capture_output=True, text=True).stdout if m else ""
        tail = "\n".join(log.strip().splitlines()[-60:])
        findings.append({"source": "ci", "path": None, "line": None,
                         "text": f"CI check `{ch['name']}` failed. Last lines of its log:\n{tail}",
                         "url": ch.get("link")})
    head_date = pr["commits"][-1]["committedDate"] if pr.get("commits") else ""
    for c in pr.get("comments") or []:
        body = (c.get("body") or "").strip()
        if (body.startswith("/fix") and c.get("authorAssociation") in TRUSTED
                and c.get("createdAt", "") > head_date):
            findings.append({"source": "founder", "path": None, "line": None,
                             "text": body[4:].strip(), "url": c.get("url")})
    for i, f in enumerate(findings, 1):
        f["id"] = f"F{i}"
    return findings


def pick_findings(findings: list[dict]) -> list[dict]:
    """The human gate: the founder chooses which findings this round fixes."""
    for f in findings:
        where = f" ({f['path']}:{f['line']})" if f["path"] else ""
        first = f["text"].splitlines()[0][:140]
        print(f"  {f['id']} [{f['source']}]{where} {first}")
    answer = input("\nWhich findings should this round fix? (e.g. 1,3 or 'all'; empty = cancel): ").strip().lower()
    if not answer:
        sys.exit("Cancelled: nothing fixed.")
    if answer == "all":
        return findings
    wanted = {f"F{x.strip().lstrip('fF')}" for x in answer.split(",") if x.strip()}
    chosen = [f for f in findings if f["id"] in wanted]
    if not chosen:
        sys.exit("No matching findings chosen.")
    return chosen


def fix_rounds_done(repo: Path) -> int:
    log = git(repo, "log", "origin/main..HEAD", "--format=%B")
    return len(set(re.findall(r"^Fix-Round: (\d+)$", log, re.M)))


def brief_for_branch(repo: Path, branch: str, files: list[str]) -> str:
    """The brief behind this PR: from the factory run that built it, else a brief file the PR touches."""
    for rec in RUNS.glob("*/run.json"):
        r = json.loads(rec.read_text())
        if r.get("branch") == branch and r.get("brief_text"):
            return r["brief_text"]
    for f in files:
        if f.startswith("briefs/") and f.endswith(".md") and (repo / f).is_file():
            return (repo / f).read_text()
    return ""


def findings_text(findings: list[dict]) -> str:
    out = []
    for f in findings:
        where = f" in {f['path']} line {f['line']}" if f["path"] else ""
        out.append(f"### {f['id']} ({f['source']}{where})\n{f['text']}")
    return "\n\n".join(out)


def reported_fixed(reply: str, chosen: list[dict]) -> list[str]:
    """IDs the fixer reports as fixed ("F1: fixed"). "Not fixed", or no line at all, does not count."""
    return [f["id"] for f in chosen
            if re.search(rf"^[\s*-]*{f['id']}\b[\s:*—–-]*fixed\b", reply, re.M | re.I)
            and not re.search(rf"^[\s*-]*{f['id']}\b[\s:*—–-]*not fixed\b", reply, re.M | re.I)]


def resolve_threads(repo: Path, record: dict) -> None:
    """Host-side, after the push: close the review threads this round fixed, so the next round does not
    list them again. The code review looks at the PR again and opens a new thread if a problem remains."""
    q = "mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{isResolved}}}"
    record["threads_resolved"], record["threads_not_resolved"] = [], []
    for f in record["findings"]:
        if f["id"] not in record["fixed"] or not f.get("thread_id"):
            continue
        out = subprocess.run(["gh", "api", "graphql", "-f", f"query={q}", "-f", f"id={f['thread_id']}"],
                             cwd=repo, env=gh_env(), capture_output=True, text=True)
        record["threads_resolved" if out.returncode == 0 else "threads_not_resolved"].append(f["id"])
    if record["threads_not_resolved"]:
        print(f"Warning: could not close the review threads for {', '.join(record['threads_not_resolved'])}; "
              "close them on GitHub, or skip them in the next round.")


def cmd_fix(args: argparse.Namespace) -> None:
    fc = factory_commit()
    repo = Path(args.repo).resolve()
    ensure_current(repo, "The product repo")
    pr = gh_json(repo, "pr", "view", str(args.pr), "--json",
                 "number,state,headRefName,headRefOid,isCrossRepository,title,url,files,comments,commits")
    pr["nameWithOwner"] = gh_json(repo, "repo", "view", "--json", "nameWithOwner")["nameWithOwner"]
    if pr["state"] != "OPEN":
        sys.exit(f"PR #{args.pr} is {pr['state']}, not open.")
    if pr["isCrossRepository"]:
        sys.exit("Fork PRs are not fixed by the factory.")
    branch = pr["headRefName"]
    git(repo, "fetch", "-q", "origin", branch)
    git(repo, "checkout", "-q", "-B", branch, f"origin/{branch}")
    try:
        rounds = fix_rounds_done(repo)
        if rounds >= MAX_FIX_ROUNDS:
            sys.exit(f"This PR already had {rounds} fix rounds. The factory stops here: a human takes over.")
        findings = collect_findings(repo, pr)
        if not findings:
            sys.exit("No open findings: no unresolved code review comments, failed checks or new /fix notes.")
        print(f"PR #{pr['number']} {pr['title']} (branch {branch}, fix round {rounds + 1} of {MAX_FIX_ROUNDS})\n"
              f"Open findings:")
        chosen = pick_findings(findings)
        who = github_identity()

        run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        run_dir = RUNS / run_id
        run_dir.mkdir(parents=True)
        record = {
            "run_id": run_id, "kind": "fix", "pr": pr["number"], "pr_url": pr["url"], "branch": branch,
            "brief": f"pr-{pr['number']}-fix-round",  # used in commit messages
            "round": rounds + 1, "factory_commit": fc, "repo": str(repo), "start_commit": pr["headRefOid"],
            "agent": "claude-code 2.1.353 (headless, Team seat)",
            "models": {"fixtest": TEST_MODEL, "fix": BUILD_MODEL},
            "findings": findings, "chosen": [f["id"] for f in chosen],
            "approval": {"by": who["login"], "github_id": who["id"], "source": "gh api user", "at": now()},
            "created_at": now(), "status": "fixing",
        }
        save_record(run_dir, record)
        brief = brief_for_branch(repo, branch, [f["path"] for f in pr["files"]])
        context = (f"## Findings to fix\n{findings_text(chosen)}\n\n"
                   + (f"## Brief\n{brief}\n" if brief else "## Brief\n(none found for this PR)\n"))

        # A problem that was already there (and maybe not chosen) must not block the round; a new one must.
        # Settings come from main, not from the PR's branch: the host runs the commands they name.
        settings = load_settings(repo, "origin/main", app_commit="HEAD")
        start_checks(repo, settings)
        failed_at_start = {k for k, c in run_checks(repo, settings).items() if check_failed(c) and not check_broken(c)}

        # 1) Tester: every test change goes through the tester, committed before any code changes.
        msg = (
            f"You are the TESTER in a fix round for pull request #{pr['number']}. A founder chose the findings below. "
            "For each finding:\n"
            "- If it is about a test (weak, wrong or missing), change or add that test so it checks the exact "
            "expected behaviour from the brief.\n"
            "- If it is about the code, add a regression test that FAILS with the current code and will pass once "
            f"the code is fixed, when such a test is possible. Name it {naming_rule(settings, 'fix')}. If no test can show it "
            "(for example a missing document), say so.\n"
            f"Rules: change files ONLY under {settings.tests_text}. Do not fix the code. Each test checks one exact result; never "
            f"accept several outcomes. {BEHAVIOUR_ONLY} Follow AGENTS.md and use the existing test helpers. "
            f"\n{runner_notes(settings)}{tester_commands(settings)} Do not commit. "
            "Finish with a list: finding → test name → fails or passes now.\n\n" + context
        )
        t_stage = run_with_retry("fixtest", TEST_MODEL, repo, run_dir, msg, TEST_BUDGET_USD, settings,
                                 lambda: test_files_problem(repo, settings, ignore=failed_at_start))
        t_stage["reply"] = t_stage["reply"][-3000:]
        record["test_stage"] = t_stage
        outside = changed_outside_tests(repo, "HEAD", settings)
        test_files = new_test_files(repo, settings)
        record["tests"] = {"files": test_files, "changed_outside_tests": outside}
        if t_stage["stopped"] or outside:
            record["status"] = "tester_out_of_scope" if outside else (
                "seat_limit" if t_stage["seat_limit_hit"] else "test_error")
            keep_partial_work(repo, record)
            save_record(run_dir, record)
            sys.exit(f"Fix round stopped: {record['status']}. Nothing pushed. Record: {run_dir}")
        record["tests"]["failed_checks"] = failed_test_file_checks(repo, test_files, settings, ignore=failed_at_start)
        for key, check in record["tests"]["failed_checks"].items():
            record["status"] = f"tester_{key}_failed"
            keep_partial_work(repo, record)
            save_record(run_dir, record)
            sys.exit(f"{check['label']} found problems in the changed tests:\n{check['output']}\n"
                     f"Nothing pushed. Record: {run_dir}")
        trailers = (f"Factory-Run: {run_id}\nFix-Round: {record['round']}\nApproved-By: {who['login']}")
        if test_files:
            before = run_new_tests(repo, run_dir, "tests-before-fix", test_files, settings)
            record["tests"]["failing_before_fix"] = sorted(
                {n for n, o in before["outcomes"].items() if o == "failed"} | set(test_names(repo, before["not_loaded"])))
            git(repo, "add", "--", *changed_tests(repo, "HEAD", settings))  # test data files too
            git(repo, "commit", "-q", "-m",
                f"factory fix tests: PR #{pr['number']} round {record['round']}\n\n"
                f"Findings: {', '.join(record['chosen'])}\n\n{trailers}")
            record["tests"]["commit"] = git(repo, "rev-parse", "HEAD")
            print(f"Tester: changed {', '.join(test_files)}; "
                  f"{len(record['tests']['failing_before_fix'])} test(s) fail before the fix.")
        tests_commit = git(repo, "rev-parse", "HEAD")

        # 2) Fixer: changes the code, never the tests. It may only propose tests.
        msg = (
            f"You are the FIXER in a fix round for pull request #{pr['number']}. Fix exactly the findings below in "
            "this repository, and nothing else. "
            + (f"A separate tester has already changed or added tests for them: {', '.join(test_files)}. "
               "Make every test pass. " if test_files else "")
            + f"Do NOT edit, add or delete anything under {settings.tests_text}. If a test is missing or wrong, do not write it: "
            "describe it under a final heading `## Proposed tests` (one line each), and the tester will handle it "
            "in the next round. "
            f"{builder_commands(settings)} "
            "Follow AGENTS.md. Do not commit or push. Before any proposed tests, write one line per finding, "
            "exactly `F1: fixed` or `F1: not fixed, <why>`. Count a finding as fixed if the tester's change "
            "already covers it.\n\n"
            + context
        )
        f_stage = run_with_retry("fix", BUILD_MODEL, repo, run_dir, msg, BUILD_BUDGET_USD, settings,
                                 lambda: tests_and_code_problem(repo, tests_commit, settings, ignore=failed_at_start))
        reply = f_stage.pop("reply")
        record["fix_stage"] = f_stage
        record["fixer_reply"] = reply[-3000:]
        record["fixed"] = reported_fixed(reply, chosen)
        m = re.search(r"^##\s*Proposed tests\s*$(.*)", reply, re.M | re.S)
        record["proposed_tests"] = m.group(1).strip()[:2000] if m else ""

        record["fixer_changed_tests"] = changed_tests(repo, tests_commit, settings)
        record["changed_protected"] = changed_protected(repo, tests_commit, settings)
        test = run_tests(repo, settings)
        record["host_tests"] = {"exit_code": test["exit_code"], "tail": test["tail"]}
        record.update(run_checks(repo, settings))
        record["coverage"] = coverage_text(repo, settings)
        record["changed_files"] = git(repo, "status", "--porcelain").splitlines()
        if record["fixer_changed_tests"]:
            record["status"] = "fixer_changed_tests"
        elif record["changed_protected"]:
            record["status"] = "changed_protected_files"
            print(f"The fixer changed files no agent may change: {', '.join(record['changed_protected'])}")
        elif f_stage["stopped"]:
            record["status"] = "seat_limit" if f_stage["seat_limit_hit"] else "fix_error"
        elif test["exit_code"] != 0:
            record["status"] = "fix_failed_tests"
        elif failed := first_failed_check(record, settings, ignore=failed_at_start):
            record["status"] = f"{failed}_failed"
        elif not record["changed_files"] and not test_files:
            record["status"] = "nothing_changed"
        else:
            if record["changed_files"]:
                git(repo, "add", "-A")
                git(repo, "commit", "-q", "-m",
                    f"factory fix: PR #{pr['number']} round {record['round']}\n\n"
                    f"Findings: {', '.join(record['chosen'])}\n\n{trailers}")
            git(repo, "push", "-q", "origin", f"HEAD:{branch}")
            record["result_commit"] = git(repo, "rev-parse", "HEAD")
            record["status"] = "pushed"
        if record["status"] != "pushed":
            keep_partial_work(repo, record)
        save_record(run_dir, record)
        if record["status"] == "pushed":
            resolve_threads(repo, record)
            save_record(run_dir, record)
            post_fix_comment(repo, record, settings)
        print(json.dumps({k: record.get(k) for k in ("status", "round", "chosen", "fixed", "threads_resolved", "host_tests",
                                                     *(c.key for c in settings.checks), "coverage",
                                                     "proposed_tests")}, indent=2))
        if record["status"] != "pushed":
            print(f"Nothing pushed. Local work is on branch {branch}. Record: {run_dir}")
    finally:
        git(repo, "checkout", "-q", "main")


def post_fix_comment(repo: Path, record: dict, s: Settings) -> None:
    """Host-side: say what this round did, then ask the code review to look again."""
    t, f = record.get("test_stage", {}), record.get("fix_stage", {})
    body = (
        f"**Factory fix, round {record['round']} of {MAX_FIX_ROUNDS}** (run `{record['run_id']}`, "
        f"chosen by @{record['approval']['by']})\n\n"
        f"- Findings fixed, as reported by the fixer: {', '.join(record['fixed']) or 'none'}\n"
        f"- Chosen but not reported fixed: {', '.join(i for i in record['chosen'] if i not in record['fixed']) or 'none'}\n"
        f"- Review threads closed: {', '.join(record['threads_resolved']) or 'none'}\n"
        f"- Tests changed by the tester: {', '.join(record['tests']['files']) or 'none'}"
        f" ({len(record['tests'].get('failing_before_fix', []))} failed before the fix)\n"
        f"- Fixer changed tests: {'yes' if record['fixer_changed_tests'] else 'no'}\n"
        f"- Sent back once by the factory's checks: tester {retry_text(t)}, fixer {retry_text(f)}\n"
        + check_rows(record, s, "- {label}: {result}\n") +
        f"- Host tests: {' '.join(record['host_tests']['tail'])}; coverage: {record.get('coverage') or 'n/a'}\n"
        f"- Seat usage, 5-hour window: tests {seat_text(t)}; fix {seat_text(f)}\n"
        + (f"\n**Tests the fixer proposes** (for the tester in the next round; add a `/fix` note to choose them):\n"
           f"{record['proposed_tests']}\n" if record.get("proposed_tests") else "")
    )
    old_name = (repo / ".github/workflows/claude_review.yml").is_file()
    for text in (body, "/claude-review" if old_name else "/code-review"):
        subprocess.run(["gh", "pr", "comment", str(record["pr"]), "--body", text], cwd=repo, env=gh_env(),
                       capture_output=True, text=True)



def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("plan"); a.add_argument("--brief", required=True); a.add_argument("--repo", required=True)
    a.add_argument("--parallel", action="store_true",
                   help="plan even though you have an open factory code PR (only for independent features)")
    a = sub.add_parser("smoke", help="check the seat login in Docker and the tester's write limit (~1 min)")
    a.add_argument("--retry", action="store_true",
                   help="instead, make a real agent do one retry on a planted problem, in a temporary repo")
    a = sub.add_parser("approve"); a.add_argument("--run", required=True)
    a = sub.add_parser("build"); a.add_argument("--run", required=True)
    a = sub.add_parser("fix", help="fix chosen review/CI findings on an open PR (tester, then fixer)")
    a.add_argument("--repo", required=True); a.add_argument("--pr", required=True, type=int)
    args = p.parse_args()
    {"smoke": cmd_smoke, "plan": cmd_plan, "approve": cmd_approve, "build": cmd_build,
     "fix": cmd_fix}[args.cmd](args)


if __name__ == "__main__":
    main()
