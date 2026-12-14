import json
import subprocess
from types import SimpleNamespace

import pytest

from codepilot.webhook import TaskStore
from codepilot.webhook_runner import GitHubTaskRunner


@pytest.mark.parametrize("approved", [True, False])
def test_pending_survives_restart_and_decides_once(tmp_path, monkeypatch, approved):
    source = tmp_path / "repo"
    source.mkdir()
    subprocess.run(["git", "init", str(source)], check=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.name=T", "-c", "user.email=t@example.invalid",
                    "commit", "--allow-empty", "-m", "base"], check=True)
    store = TaskStore(tmp_path / "tasks.sqlite")
    store.enqueue(delivery_id="1", repository="org/r", event="issues", instruction="fix")
    task = store.claim_next()
    key = task["task_id"]
    runner = GitHubTaskRunner({"org/r": source}, test_commands={"org/r": "pytest"},
                              workspace_root=tmp_path / "trees", reports_root=tmp_path / "reports")
    real = subprocess.run
    def fake(cmd, **kw):
        if "--result-json" in cmd:
            from pathlib import Path
            Path(cmd[cmd.index("--result-json")+1]).write_text(json.dumps(
                {"status": "needs_approval", "run_id": "a"*32}))
            return SimpleNamespace(returncode=3)
        return real(cmd, **kw)
    monkeypatch.setattr(subprocess, "run", fake)
    store.finish(key, result=runner(task))
    store = TaskStore(store.path)
    assert store.get(key)["status"] == "needs_approval"
    tree = tmp_path / "trees" / key
    assert tree.is_dir() and store.claim_next() is None
    def resume(**kw):
        assert kw["approved"] is approved
        if approved:
            (tree / "fixed.py").write_text("x=1")
        return {"delivery": "applied" if approved else "rejected",
                "result": {"test_result": {"ok": True, "exit_code": 0}, "tokens": 1, "elapsed_ms": 2}}
    monkeypatch.setattr("codepilot.run_graph.resume_durable_run", resume)
    runner.decide(store, key, approved=approved)
    assert not tree.exists()
    assert store.get(key)["status"] == ("succeeded" if approved else "failed")
    with pytest.raises(ValueError):
        runner.decide(store, key, approved=True)


def test_chat_replacement_and_confirmation(tmp_path, monkeypatch):
    from codepilot.chat import converse
    lines = iter(["old", "/fix", "corrected", "/fix", "确认"])
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    calls = []
    model = SimpleNamespace(complete=lambda *a, **kw: SimpleNamespace(text="ok"))
    converse(SimpleNamespace(repo=tmp_path, test_command="pytest"), model,
             lambda argv, **kw: calls.append(argv) or 3)
    assert len(calls) == 1 and calls[0][calls[0].index("--task")+1] == "corrected"
