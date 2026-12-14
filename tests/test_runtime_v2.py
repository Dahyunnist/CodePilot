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
    monkeypatch.delenv("CODEPILOT_WARM_SANDBOX_POOL", raising=False)
    real = subprocess.run
    def fake(cmd, **kw):
        if "--result-json" in cmd:
            assert "CODEPILOT_WARM_SANDBOX_POOL" not in kw["env"]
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


@pytest.mark.parametrize("path", ["tests/check.py", "test_a.py", "a_test.py", "conftest.py",
                                  "pyproject.toml", "pytest.ini", ".github/workflows/check.yml"])
def test_protected_acceptance(tmp_path, path):
    from codepilot.tools.edit import apply_patch, PatchError
    target = tmp_path / path
    target.parent.mkdir(exist_ok=True, parents=True)
    target.write_text("assert False")
    with pytest.raises(PatchError, match="验收"):
        apply_patch(tmp_path, path, "False", "True")
    assert target.read_text() == "assert False"


def test_qualified_pages(tmp_path):
    from codepilot.repository_index import find_references
    (tmp_path / "a.py").write_text("from shop import pay as p\nimport other as o\np()\no.pay()\np()")
    ctx = SimpleNamespace(repo_root=tmp_path)
    page = find_references(ctx, "shop.pay", limit=1, offset=1)
    assert "a.py:5 " in page and "a.py:4 " not in page
    assert "other.pay" in find_references(ctx, "pay")


@pytest.mark.parametrize("outcome", ["not_ready", "timeout"])
def test_unreviewable_result_is_failed(tmp_path, outcome):
    store = TaskStore(tmp_path / "jobs.db")
    store.enqueue(delivery_id="x", repository="org/r", event="issues", instruction="fix")
    key = store.claim_next()["task_id"]
    store.finish(key, result={"status": outcome})
    assert store.get(key)["status"] == "failed"


def test_patch_evidence(tmp_path):
    from codepilot.tools.registry import ToolRegistry
    from codepilot.schemas import ToolCall
    (tmp_path / "a.py").write_bytes(b"# line\r\nx=2")
    tool = ToolRegistry(tmp_path, ["pytest"])
    result = tool.execute(ToolCall(id="p", name="apply_patch",
                          arguments={"path": "a.py", "old_text": "2", "new_text": "30"}))
    assert result.evidence == dict(path="a.py", start_line=2, removed_chars=1, inserted_chars=2)


def test_latest_fields_replace_older_draft():
    from codepilot.chat import _draft
    assert _draft(["旧任务", "更正：修复计价", "约束：元", "约束：分", "验收：整数"]) == (
        "目标：修复计价\n约束：分\n验收：整数")


def test_bounded_output_keeps_failure_tail():
    from codepilot.tools.execute import _truncate
    output = _truncate("start" + "." * 200 + "FAILED test_cart", 80)
    assert len(output) == 80 and output.startswith("start") and "FAILED test_cart" in output and output.endswith("... output truncated")
