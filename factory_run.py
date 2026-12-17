"""Lean AI software factory: brief -> plan (read-only) -> human approval -> tests -> build -> PR.

Uses the OpenHands SDK. The agent runs in a pinned Docker image; this host script
checks freshness and approvals, runs tests, commits, pushes and opens the PR.
The agent never holds the GitHub token.

Usage (run from the factory repo root):
  uv run factory_run.py plan    --repo ../provenant-test --brief briefs/003-x.md
  uv run factory_run.py approve --run <run-id>   # approver = GitHub login in gh-factory
  uv run factory_run.py build   --run <run-id>   # tester, then builder; pushes factory/<run-id>, opens a PR

Rules enforced here:
  - the factory checkout must equal origin/main (everyone runs the latest factory)
  - the product repo must be on main, clean, and equal to origin/main
  - the brief must be committed in the product repo (reviewed like code)
  - build = two agents in a fixed order: a tester writes the tests first (it may change only
    tests/), then a builder writes the code (it may not change tests/). Checked by the host.
The model key comes from the environment or ./.env (ANTHROPIC_API_KEY); it is never printed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")

from dotenv import load_dotenv  # noqa: E402
from pydantic import SecretStr  # noqa: E402

from openhands.sdk import LLM, Agent, Conversation, Event  # noqa: E402
from openhands.sdk.conversation.exceptions import ConversationRunError  # noqa: E402
from openhands.sdk.hooks import HookConfig  # noqa: E402
from openhands.sdk.security.confirmation_policy import NeverConfirm  # noqa: E402
from openhands.tools.preset.default import get_default_tools  # noqa: E402
from openhands.tools.preset.planning import (  # noqa: E402
    format_plan_structure,
    get_planning_tools,
)
from openhands.workspace import DockerWorkspace  # noqa: E402

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"
# Factory GitHub identity lives in its own gh config dir, separate from other accounts.
GH_CONFIG_DIR = Path(os.environ.get("FACTORY_GH_CONFIG_DIR", Path.home() / ".config" / "gh-factory"))
IMAGE = "ghcr.io/openhands/agent-server:1.68.0-python"  # pinned, never "latest"
# One model per stage: stronger model plans, cheaper model codes.
PLAN_MODEL = "anthropic/claude-opus-5-5"
BUILD_MODEL = "anthropic/claude-sonnet-5-5"
TEST_MODEL = "anthropic/claude-sonnet-5-5"
# Hard stop per stage. OpenHands checks it between steps, so a stage can go over by one model call.
# Planning reads the whole knowledge base and writes a long plan, so it gets more than building.
# FACTORY_BUDGET_USD sets both; FACTORY_PLAN_BUDGET_USD / FACTORY_BUILD_BUDGET_USD win over it.
_ALL = os.environ.get("FACTORY_BUDGET_USD")
PLAN_BUDGET_USD = float(os.environ.get("FACTORY_PLAN_BUDGET_USD", _ALL or "2.00"))
BUILD_BUDGET_USD = float(os.environ.get("FACTORY_BUILD_BUDGET_USD", _ALL or "1.00"))
TEST_BUDGET_USD = float(os.environ.get("FACTORY_TEST_BUDGET_USD", _ALL or "1.00"))
REPO_IN_CONTAINER = "/workspace/repo"
RUN_IN_CONTAINER = "/workspace/run"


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


def make_llm(model: str, usage_id: str) -> LLM:
    load_dotenv(HERE / ".env")
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        sys.exit("ANTHROPIC_API_KEY is not set (environment or factory .env).")
    return LLM(model=model, api_key=SecretStr(key), usage_id=usage_id)


def workspace(repo: Path, run_dir: Path) -> DockerWorkspace:
    return DockerWorkspace(
        server_image=IMAGE,
        platform="linux/arm64",
        working_dir=REPO_IN_CONTAINER,
        volumes=[f"{repo}:{REPO_IN_CONTAINER}", f"{run_dir}:{RUN_IN_CONTAINER}"],
    )


def run_stage(stage: str, agent: Agent, repo: Path, run_dir: Path, message: str, budget: float,
              hook_config: HookConfig | None = None) -> dict:
    """Run one agent stage in Docker; log every event; return metrics."""
    events_file = (run_dir / f"{stage}-events.jsonl").open("a")
    counts: dict[str, int] = {}

    def on_event(event: Event) -> None:
        kind = type(event).__name__
        counts[kind] = counts.get(kind, 0) + 1
        events_file.write(event.model_dump_json() + "\n")
        events_file.flush()

    started = time.monotonic()
    with workspace(repo, run_dir) as ws:
        conv = Conversation(
            agent=agent,
            workspace=ws,
            callbacks=[on_event],
            max_budget_per_run=budget,
            tags={"stage": stage, "run": run_dir.name},
            hook_config=hook_config,
        )
        conv.set_confirmation_policy(NeverConfirm())
        conv.send_message(message)
        stop = None
        try:
            conv.run()
        except ConversationRunError as exc:  # e.g. the budget stopped the run
            err = exc.conversation_error
            stop = {"code": getattr(err, "code", None) or type(exc.original_exception).__name__,
                    "detail": getattr(err, "detail", None) or str(exc)}
        metrics = conv.conversation_stats.get_combined_metrics()
        usage = metrics.accumulated_token_usage
        result = {
            "status": str(conv.state.execution_status),
            "seconds": round(time.monotonic() - started, 1),
            "cost_usd": round(metrics.accumulated_cost, 4),
            "prompt_tokens": usage.prompt_tokens if usage else None,
            "completion_tokens": usage.completion_tokens if usage else None,
            "cache_read_tokens": usage.cache_read_tokens if usage else None,
            "event_counts": counts,
            "budget_usd": budget,
            "over_budget": bool(stop and (stop["code"] == "MaxBudgetReached" or "budget" in stop["detail"].lower())),
            "stopped": stop,
        }
        conv.close()
    events_file.close()
    return result


def cmd_plan(args: argparse.Namespace) -> None:
    factory_commit = ensure_current(HERE, "The factory repo")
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
        "factory_commit": factory_commit,
        "product_remote": git(repo, "remote", "get-url", "origin"),
        "brief_text": brief.read_text(),
        "repo": str(repo),
        "start_commit": start_commit,
        "start_branch": git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
        "agent": "openhands-sdk 1.68.0",
        "image": IMAGE,
        "models": {"plan": PLAN_MODEL, "test": TEST_MODEL, "build": BUILD_MODEL},
        "started_by": started_by,
        "parallel_override": args.parallel,
        "open_prs_at_plan": in_flight,
        "created_at": now(),
        "status": "planning",
    }
    save_record(run_dir, record)

    llm = make_llm(PLAN_MODEL, "planner")
    plan_path = f"{RUN_IN_CONTAINER}/PLAN.md"
    planner = Agent(
        llm=llm,
        tools=get_planning_tools(plan_path=plan_path),  # glob, grep, PLAN.md-only editor
        system_prompt_filename="system_prompt_planning.j2",
        system_prompt_kwargs={"plan_structure": format_plan_structure()},
    )
    msg = (
        f"Write an implementation plan for the brief below for the repository at {REPO_IN_CONTAINER}. "
        f"Write the plan only to {plan_path}. List any assumptions explicitly. "
        "First read AGENTS.md, then docs/knowledge/, docs/decisions/ and docs/features/ in the "
        "repository, and follow them. The plan must include updating "
        f"docs/features/{brief.stem}.md.\n\n"
        + (
            "Work in flight: these open pull requests are NOT on main yet, so you cannot see their code. "
            "Do not reuse the names, IDs, numbers or new files they introduce; where your change touches "
            "the same files, say so in the plan under Assumptions.\n"
            f"{in_flight_text(in_flight)}\n\n"
            if in_flight else ""
        )
        + record["brief_text"]
    )
    record["plan_stage"] = run_stage("plan", planner, repo, run_dir, msg, PLAN_BUDGET_USD)

    # Enforcement check: the planning stage must not have changed the repo.
    changed = git(repo, "status", "--porcelain")
    record["plan_stage"]["repo_changed"] = bool(changed)
    if changed:
        record["status"] = "failed_plan_changed_repo"
    elif record["plan_stage"]["over_budget"]:
        record["status"] = "over_budget"
    elif record["plan_stage"]["stopped"]:
        record["status"] = "plan_error"
    else:
        record["status"] = "awaiting_approval"
    plan_file = run_dir / "PLAN.md"
    plan_text = plan_file.read_text() if plan_file.exists() else ""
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
        "plan_sha256": __import__("hashlib").sha256(plan.encode()).hexdigest(),
        "confirmed_read_plan": True,
        "criteria_missing_in_plan": missing,
    }
    record["status"] = "approved"
    save_record(run_dir, record)
    print(f"Approved by GitHub user {who['login']}" + (" (self-approval, recorded)." if self_approval else "."))


def cmd_build(args: argparse.Namespace) -> None:
    run_dir = RUNS / args.run
    record = load_record(run_dir)
    if record.get("status") != "approved":
        sys.exit("Refusing to build: the plan has no recorded approval.")
    plan = (run_dir / "PLAN.md").read_text()
    sha = __import__("hashlib").sha256(plan.encode()).hexdigest()
    if sha != record["approval"]["plan_sha256"]:
        sys.exit("Refusing to build: PLAN.md changed after approval.")
    record["build_factory_commit"] = ensure_current(HERE, "The factory repo")
    repo = Path(record["repo"])
    # main may have moved (another founder merged). Build from the planned commit anyway;
    # GitHub's up-to-date rule and CI then test this change combined with the new main.
    record["main_at_build"] = ensure_current(repo, "The product repo")
    record["main_moved_since_plan"] = record["main_at_build"] != record["start_commit"]
    if record["main_moved_since_plan"]:
        print("Note: main moved since planning. Building from the planned commit; "
              "the PR will need 'Update branch' and CI will re-test the combined code.")

    branch = f"factory/{record['run_id']}"
    git(repo, "checkout", "-q", "-b", branch, record["start_commit"])
    record["branch"] = branch
    record["status"] = "building"
    save_record(run_dir, record)

    # Stage 1: the tester writes the tests from the brief, before any code exists.
    if not run_tester(repo, run_dir, record, plan):
        keep_partial_work(repo, record)
        git(repo, "checkout", "-q", "main")
        save_record(run_dir, record)
        print(json.dumps({k: record.get(k) for k in ("status", "branch", "tests")}, indent=2))
        return

    # Stage 2: the builder writes the code until those tests pass. It may not change tests/.
    builder = Agent(llm=make_llm(BUILD_MODEL, "builder"), tools=get_default_tools(enable_browser=False))
    msg = (
        "Implement the APPROVED plan below in this repository. Follow it; do not expand scope. "
        "A separate tester has already written and committed the tests for this brief: "
        f"{', '.join(record['tests']['files'])}. Make them pass, and keep all other tests passing. "
        "Do NOT edit, add or delete anything under tests/. If you believe a test is wrong, leave it "
        "unchanged and explain which test and why in your final message. "
        "Python tools may need installing in this container (e.g. `pip install uv` then `uv run pytest -q`). "
        "Follow AGENTS.md. Do not commit, push, or create files outside the repository.\n\n"
        f"## Brief\n{record['brief_text']}\n\n## Approved plan\n{plan}"
    )
    record["build_stage"] = run_stage("build", builder, repo, run_dir, msg, BUILD_BUDGET_USD)

    # Host-side verification and commit: the agents never commit.
    record["builder_changed_tests"] = changed_paths(repo, record["tests"]["commit"], "tests/")
    test = subprocess.run(
        ["uv", "run", "--quiet", "pytest", "-q"], cwd=repo, capture_output=True, text=True
    )
    record["host_tests"] = {"exit_code": test.returncode, "tail": test.stdout.strip().splitlines()[-1:]}
    record["coverage"] = coverage_percent(repo)
    record["tests"]["cases_after_build"] = collected_cases(repo, record["tests"]["files"])
    record["changed_files"] = git(repo, "status", "--porcelain").splitlines()
    if record["builder_changed_tests"]:
        record["status"] = "builder_changed_tests"
        keep_partial_work(repo, record)
    elif record["build_stage"]["over_budget"] or record["build_stage"]["stopped"]:
        record["status"] = "over_budget" if record["build_stage"]["over_budget"] else "build_error"
        keep_partial_work(repo, record)
    elif test.returncode == 0 and record["changed_files"]:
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
        open_pr(repo, record, plan)
    else:
        record["status"] = "build_failed"
        keep_partial_work(repo, record)
    git(repo, "checkout", "-q", "main")
    save_record(run_dir, record)
    print(json.dumps({k: record.get(k) for k in ("status", "branch", "pr_url", "host_tests", "build_stage")}, indent=2))


ONLY_TESTS_HOOK = """import json, sys
inp = json.load(sys.stdin).get("tool_input") or {}
if inp.get("command") != "view" and not str(inp.get("path", "")).startswith("/workspace/repo/tests/"):
    print("Blocked: the tester may only change files under tests/.", file=sys.stderr)
    sys.exit(2)
"""


def changed_paths(repo: Path, since: str, prefix: str, inside: bool = True) -> list[str]:
    """Paths changed since a commit (committed, staged, unstaged or untracked), filtered by prefix."""
    paths = set(git(repo, "diff", "--name-only", since).splitlines())
    paths |= set(git(repo, "ls-files", "--others", "--exclude-standard").splitlines())
    return sorted(p for p in paths if p and p.startswith(prefix) == inside)


def run_pytest_junit(repo: Path, out: Path, files: list[str]) -> dict:
    """Run pytest on some files; return per-test outcomes from the JUnit report."""
    import xml.etree.ElementTree as ET
    proc = subprocess.run(["uv", "run", "--quiet", "pytest", "-q", f"--junitxml={out}", *files],
                          cwd=repo, capture_output=True, text=True)
    outcomes: dict[str, str] = {}
    if out.exists():
        for case in ET.parse(out).iter("testcase"):
            failed = any(c.tag in ("failure", "error") for c in case)
            skipped = any(c.tag == "skipped" for c in case)
            outcomes[case.get("name", "")] = "failed" if failed else "skipped" if skipped else "passed"
    return {"exit_code": proc.returncode, "tail": proc.stdout.strip().splitlines()[-1:], "outcomes": outcomes}


def collected_cases(repo: Path, files: list[str]) -> int | None:
    """Number of test cases pytest collects (parametrised cases counted separately)."""
    proc = subprocess.run(["uv", "run", "--quiet", "pytest", "-q", "--collect-only", *files],
                          cwd=repo, capture_output=True, text=True)
    m = re.search(r"(\d+) tests? collected", proc.stdout)
    return int(m.group(1)) if m else None


def coverage_percent(repo: Path) -> float | None:
    """Line coverage of app/ for the whole suite, if pytest-cov is installed in the product repo."""
    proc = subprocess.run(["uv", "run", "--quiet", "pytest", "-q", "--cov=app", "--cov-report=term"],
                          cwd=repo, capture_output=True, text=True)
    m = re.search(r"^TOTAL\s+.*?(\d+)%\s*$", proc.stdout, re.M)
    return float(m.group(1)) if m else None


def run_tester(repo: Path, run_dir: Path, record: dict, plan: str) -> bool:
    """Tester stage. Returns True when the tests are committed and the builder may start."""
    (run_dir / "hooks").mkdir(exist_ok=True)
    (run_dir / "hooks" / "only_tests.py").write_text(ONLY_TESTS_HOOK)
    hooks = HookConfig.model_validate({"pre_tool_use": [{"matcher": "file_editor", "hooks": [
        {"command": f"python3 {RUN_IN_CONTAINER}/hooks/only_tests.py"}]}]})
    tester = Agent(llm=make_llm(TEST_MODEL, "tester"), tools=get_default_tools(enable_browser=False))
    msg = (
        "You are the TESTER. Write the automated tests for the brief below BEFORE any code exists. "
        "A separate builder will write the code afterwards and is not allowed to change your tests. "
        "Rules:\n"
        "- Change files ONLY under tests/. Never edit app/, docs/, pyproject.toml or anything else.\n"
        "- Test what the BRIEF requires, not what you guess the code will do. Use the brief's examples, "
        "and add the edge cases a wrong implementation would get wrong: near-misses that must be allowed "
        "and unusual forms that must still be denied.\n"
        "- Every acceptance criterion AC-n gets at least one test named test_acN_<what>.\n"
        "- Each test must check the exact expected result (status, body, rule ID). Never accept "
        "several outcomes, e.g. `status in (200, 403)`.\n"
        "- Hypothesis is available for property-based tests; use it where many inputs of one shape "
        "must behave the same.\n"
        "- Follow AGENTS.md and tests/helpers.py. Import the new rule's module only if the plan names it.\n"
        "- Run your tests: tests that need the new code are expected to FAIL now; that is correct. "
        "Fix only errors in the tests themselves. Do not write the feature code.\n"
        "Python tools may need installing (e.g. `pip install uv` then `uv run pytest -q`). "
        "Do not commit or push. Finish with the list of test names and the AC each covers.\n\n"
        f"## Brief\n{record['brief_text']}\n\n## Approved plan (for names and file paths)\n{plan}"
    )
    stage = run_stage("test", tester, repo, run_dir, msg, TEST_BUDGET_USD, hook_config=hooks)
    record["test_stage"] = stage
    outside = changed_paths(repo, "HEAD", "tests/", inside=False)
    files = [p for p in changed_paths(repo, "HEAD", "tests/") if p.endswith(".py")]
    record["tests"] = {"files": files, "changed_outside_tests": outside}
    if stage["over_budget"] or stage["stopped"]:
        record["status"] = "over_budget" if stage["over_budget"] else "test_error"
        return False
    if outside:
        record["status"] = "tester_out_of_scope"
        return False
    if not files:
        record["status"] = "no_tests_written"
        return False

    # Test-first check: run the new tests before any code exists.
    # Test names come from the files themselves, so the AC check works even when the tests
    # cannot be imported yet (e.g. they import the rule module the builder will create).
    names = sorted({n for f in files for n in re.findall(r"^\s*(?:async\s+)?def (test_\w+)",
                                                         (repo / f).read_text(), re.M)})
    before = run_pytest_junit(repo, run_dir / "tests-before-code.xml", files)
    outcomes = {n: o for n, o in before["outcomes"].items() if n.split("[")[0] in names}
    import_error = not outcomes and before["exit_code"] != 0
    criteria = sorted(set(re.findall(r"\*\*AC-(\d+)\*\*", record["brief_text"])), key=int)
    record["tests"].update({
        "count": len(names),
        "import_error_before_code": import_error,
        "failed_before_code": names if import_error else
            sorted({n.split("[")[0] for n, o in outcomes.items() if o == "failed"}),
        "passed_before_code": [] if import_error else
            sorted({n.split("[")[0] for n, o in outcomes.items() if o == "passed"}
                   - {n.split("[")[0] for n, o in outcomes.items() if o == "failed"}),
        "criteria_without_test": [f"AC-{n}" for n in criteria
                                  if not any(re.match(rf"test_ac{n}(?!\d)", t) for t in names)],
    })
    git(repo, "add", "--", *files)
    git(repo, "commit", "-q", "-m",
        f"factory tests: {Path(record['brief']).stem}\n\n"
        "Written by the tester before the code.\n\n"
        f"Factory-Run: {record['run_id']}\nApproved-By: {record['approval']['by']}")
    record["tests"]["commit"] = git(repo, "rev-parse", "HEAD")
    t = record["tests"]
    note = " (the test file cannot import the new code yet, so all fail)" if t["import_error_before_code"] else ""
    print(f"Tester: {t['count']} test functions in {', '.join(files)}; {len(t['failed_before_code'])} fail before code"
          f"{note}, {len(t['passed_before_code'])} already pass; AC without test: "
          f"{', '.join(t['criteria_without_test']) or 'none'}. Cost ${stage['cost_usd']}.")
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


def open_pr(repo: Path, record: dict, plan: str) -> None:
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
        f"| Cost | plan ${p['cost_usd']}, tests ${t_stage.get('cost_usd', '-')}, build ${b['cost_usd']} |\n"
        f"| Tests written first | {t.get('count', '-')} test functions ({t.get('cases_after_build', '-')} cases) in commit `{t.get('commit', '')[:7]}`; "
        f"{len(t.get('failed_before_code', []))} failed before the code existed, "
        f"{len(t.get('passed_before_code', []))} already passed |\n"
        f"| AC without a test | {', '.join(t.get('criteria_without_test', [])) or 'none'} |\n"
        f"| Builder changed tests | {'yes' if record.get('builder_changed_tests') else 'no'} |\n"
        f"| Host tests | {' '.join(record['host_tests']['tail'])} |\n"
        f"| Coverage of app/ | {str(record.get('coverage')) + '%' if record.get('coverage') is not None else 'n/a'} |\n\n"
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


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("plan"); a.add_argument("--brief", required=True); a.add_argument("--repo", required=True)
    a.add_argument("--parallel", action="store_true",
                   help="plan even though you have an open factory code PR (only for independent features)")
    a = sub.add_parser("approve"); a.add_argument("--run", required=True)
    a = sub.add_parser("build"); a.add_argument("--run", required=True)
    args = p.parse_args()
    {"plan": cmd_plan, "approve": cmd_approve, "build": cmd_build}[args.cmd](args)


if __name__ == "__main__":
    main()
