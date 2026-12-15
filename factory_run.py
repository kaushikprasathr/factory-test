"""Lean AI software factory: brief -> plan (read-only) -> human approval -> build -> PR.

Uses the OpenHands SDK. The agent runs in a pinned Docker image; this host script
checks freshness and approvals, runs tests, commits, pushes and opens the PR.
The agent never holds the GitHub token.

Usage (run from the factory repo root):
  uv run factory_run.py plan    --repo ../provenant-test --brief briefs/003-x.md
  uv run factory_run.py approve --run <run-id>   # approver = GitHub login in gh-factory
  uv run factory_run.py build   --run <run-id>   # pushes factory/<run-id> and opens a PR

Rules enforced here:
  - the factory checkout must equal origin/main (everyone runs the latest factory)
  - the product repo must be on main, clean, and equal to origin/main
  - the brief must be committed in the product repo (reviewed like code)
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
# Hard stop per stage. OpenHands checks it between steps, so a stage can go over by one model call.
# Planning reads the whole knowledge base and writes a long plan, so it gets more than building.
# FACTORY_BUDGET_USD sets both; FACTORY_PLAN_BUDGET_USD / FACTORY_BUILD_BUDGET_USD win over it.
_ALL = os.environ.get("FACTORY_BUDGET_USD")
PLAN_BUDGET_USD = float(os.environ.get("FACTORY_PLAN_BUDGET_USD", _ALL or "2.00"))
BUILD_BUDGET_USD = float(os.environ.get("FACTORY_BUILD_BUDGET_USD", _ALL or "1.00"))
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


def run_stage(stage: str, agent: Agent, repo: Path, run_dir: Path, message: str, budget: float) -> dict:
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
        "models": {"plan": PLAN_MODEL, "build": BUILD_MODEL},
        "started_by": github_identity(),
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
        f"docs/features/{brief.stem}.md.\n\n{record['brief_text']}"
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
    missing = [f"AC-{n}" for n in criteria if not re.search(rf"\bAC-{n}(?!\d)", plan)]
    stage = record.get("plan_stage", {})
    budget = stage.get("budget_usd") or 0
    return {
        "criteria": [f"AC-{n}" for n in criteria],
        "missing_in_plan": missing,
        "plan_lines": len(plan.splitlines()),
        "cost_share_of_budget": round(stage.get("cost_usd", 0) / budget, 2) if budget else None,
    }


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

    builder = Agent(llm=make_llm(BUILD_MODEL, "builder"), tools=get_default_tools(enable_browser=False))
    msg = (
        "Implement the APPROVED plan below in this repository. Follow it; do not expand scope. "
        "Add tests for every acceptance criterion and run the tests until they pass. "
        "Python tools may need installing in this container (e.g. `pip install uv` then `uv run pytest -q`). "
        "Follow AGENTS.md. Do not commit, push, or create files outside the repository.\n\n"
        f"## Brief\n{record['brief_text']}\n\n## Approved plan\n{plan}"
    )
    record["build_stage"] = run_stage("build", builder, repo, run_dir, msg, BUILD_BUDGET_USD)

    # Host-side verification and commit: the agent never commits.
    test = subprocess.run(
        ["uv", "run", "--quiet", "pytest", "-q"], cwd=repo, capture_output=True, text=True
    )
    record["host_tests"] = {"exit_code": test.returncode, "tail": test.stdout.strip().splitlines()[-1:]}
    record["changed_files"] = git(repo, "status", "--porcelain").splitlines()
    if record["build_stage"]["over_budget"] or record["build_stage"]["stopped"]:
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
    body = (
        f"Built by the factory from `{record['brief']}`.\n\n"
        "| | |\n|---|---|\n"
        f"| Factory run | `{record['run_id']}` |\n"
        f"| Factory commit | `{record['factory_commit'][:7]}` |\n"
        f"| Started by | @{record['started_by']['login']} |\n"
        f"| Plan approved by | @{record['approval']['by']} at {record['approval']['at']}"
        f"{' (self-approved: same person started the run)' if record['approval'].get('self_approval') else ''} |\n"
        f"| Planned on | `{record['start_commit'][:7]}`"
        f"{' (main has moved since: update the branch and let CI re-test)' if record.get('main_moved_since_plan') else ''} |\n"
        f"| Models | plan `{record['models']['plan']}`, build `{record['models']['build']}` |\n"
        f"| Cost | plan ${p['cost_usd']}, build ${b['cost_usd']} |\n"
        f"| Host tests | {' '.join(record['host_tests']['tail'])} |\n\n"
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
    a = sub.add_parser("approve"); a.add_argument("--run", required=True)
    a = sub.add_parser("build"); a.add_argument("--run", required=True)
    args = p.parse_args()
    {"plan": cmd_plan, "approve": cmd_approve, "build": cmd_build}[args.cmd](args)


if __name__ == "__main__":
    main()
