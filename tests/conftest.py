"""Fake agents and a tiny product repo, so whole factory runs can be tested without Docker, a seat or GitHub."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import factory_run as f


@pytest.fixture(scope="session")
def product_template(tmp_path_factory):
    repo = tmp_path_factory.mktemp("template") / "repo"
    f.write_tiny_product(repo)
    return repo


@pytest.fixture(scope="session")
def shared_venv(tmp_path_factory):
    return tmp_path_factory.mktemp("venv") / "env"


@pytest.fixture
def product(product_template, shared_venv, tmp_path, monkeypatch):
    """A fresh copy of the tiny product. All copies share one Python environment, to stay fast."""
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", str(shared_venv))
    # Fake agents rewrite a file within the same second. If its size is the same too, Python would reuse the
    # cached bytecode of the old version.
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.setattr(f, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(f, "factory_commit", lambda: "test-factory")
    monkeypatch.setattr(f, "ensure_current", lambda repo, what: f.git(repo, "rev-parse", "HEAD"))
    # The tests and checks run directly on this computer here; test_docker.py covers the real container.
    monkeypatch.setenv("RUFF_OUTPUT_FORMAT", "concise")
    monkeypatch.setattr(f, "start_checks", lambda repo, s: None)
    monkeypatch.setattr(f, "in_checks", lambda repo, words, s: subprocess.run(words, cwd=repo, capture_output=True, text=True))
    repo = tmp_path / "repo"
    shutil.copytree(product_template, repo)
    return repo


LIMIT = "LIMIT"  # script entry: the agent is stopped by the seat limit


@pytest.fixture
def agents(monkeypatch):
    """Replace the real agents. Each stage name maps to a list: what that agent writes on each call."""
    class Agents:
        script: dict[str, list] = {}
        calls: list[str] = []
        messages: list[str] = []

    a = Agents()
    a.script, a.calls, a.messages = {}, [], []

    def fake_run_stage(stage, model, repo, run_dir, message, budget, settings, system=None):
        a.calls.append(stage)
        a.messages.append(message)
        step = a.script[stage].pop(0)
        stopped = {"code": "error", "detail": "session limit reached"} if step == LIMIT else None
        if not stopped:
            for path, text in step.items():
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                (repo / path).write_text(text)
        return {"status": "stopped" if stopped else "finished", "reply": "F1: fixed", "stopped": stopped,
                "seat_limit_hit": bool(stopped), "over_budget": False, "cost_usd": 0.1, "seconds": 1,
                "permission_denials": [], "event_counts": {}, "seat_usage": None}

    monkeypatch.setattr(f, "run_stage", fake_run_stage)
    return a
