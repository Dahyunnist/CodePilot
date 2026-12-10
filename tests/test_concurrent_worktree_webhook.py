import hashlib
import hmac
import json
import subprocess
import threading
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from codepilot.pr_artifact import build_pr_summary
from codepilot.tools.execute import build_docker_command
from codepilot.webhook import TaskStore
from codepilot.webhook_runner import GitWorktreeManager
from codepilot.webhook_worker import TaskWorker
from server.app import create_app


def run_immediate_coroutine(coroutine):
    try:
        coroutine.send(None)
    except StopIteration as completed:
        return completed.value
    raise AssertionError("route unexpectedly yielded for I/O")


def test_two_signed_webhooks_run_isolated_mock_tasks_concurrently():
    repo_root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(dir=repo_root, prefix=".cp-concurrent-webhook-") as temp:
        _exercise_two_signed_webhooks_run_isolated_mock_tasks_concurrently(Path(temp))


def _exercise_two_signed_webhooks_run_isolated_mock_tasks_concurrently(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    subprocess.run(["git", "init", str(source)], check=True, capture_output=True)
    (source / "base.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(source), "add", "base.txt"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.name=Test", "-c",
                    "user.email=test@example.invalid", "commit", "-m", "base"],
                   check=True, capture_output=True)
    store = TaskStore(tmp_path / "tasks.sqlite")
    app = create_app(secret="synthetic-secret", task_store=store,
                     repositories={"example/repo": source})
    route = next(route.endpoint for route in app.routes if route.path == "/webhooks/github")
    manager = GitWorktreeManager(source, tmp_path / "worktrees")
    artifacts = tmp_path / "artifacts"
    barrier = threading.Barrier(2)
    seen = []
    errors = []
    seen_lock = threading.Lock()

    def request(delivery, instruction):
        body = json.dumps({"action": "opened", "repository": {"full_name": "example/repo"},
                           "issue": {"title": instruction, "body": instruction}}).encode()
        signature = "sha256=" + hmac.new(b"synthetic-secret", body, hashlib.sha256).hexdigest()

        async def stream():
            yield body

        return SimpleNamespace(stream=stream, headers={
            "content-length": str(len(body)), "x-hub-signature-256": signature,
            "x-github-delivery": delivery, "x-github-event": "issues"})

    def submit(args):
        delivery, instruction = args
        return run_immediate_coroutine(route(request(delivery, instruction)))

    with ThreadPoolExecutor(max_workers=2) as pool:
        accepted = list(pool.map(submit, [("delivery-a", "synthetic success"),
                                          ("delivery-b", "synthetic failure")]))
    tasks = [item["task"] for item in accepted]
    assert all(item["accepted"] for item in accepted)
    assert len({task["task_id"] for task in tasks}) == 2

    def mock_runner(task):
        try:
            worktree = manager.create(task["task_id"])
            docker_command = build_docker_command(
                worktree, ["python", "-m", "pytest", "-q"], "codepilot-runner:0.1",
                "codepilot-" + uuid.uuid4().hex[:12])
            container_name = docker_command[docker_command.index("--name") + 1]
            assert docker_command[docker_command.index("--network") + 1] == "none"
            assert "--read-only" in docker_command
            assert docker_command[docker_command.index("--memory") + 1] == "512m"
            assert docker_command[docker_command.index("--cpus") + 1] == "1"
            assert docker_command[docker_command.index("--mount") + 1].endswith(
                ",target=/workspace,readonly")
            (worktree / "result.txt").write_text(task["instruction"], encoding="utf-8")
            barrier.wait(timeout=3)
            output = artifacts / task["task_id"]
            result = build_pr_summary(worktree, task_id=task["task_id"],
                                      instruction=task["instruction"], exit_code=0,
                                      output_dir=output)
            with seen_lock:
                seen.append((task["task_id"], worktree, container_name, result["status"]))
            if "failure" in task["instruction"]:
                raise RuntimeError("synthetic failure")
            return {"status": result["status"], "container_name": container_name}
        except Exception as exc:
            with seen_lock:
                errors.append((type(exc).__name__, str(exc)))
            raise
        finally:
            manager.remove(task["task_id"])

    worker = TaskWorker(store, mock_runner, workers=2)
    try:
        assert worker.run_once() and worker.run_once()
        deadline = time.monotonic() + 4
        terminal = {"succeeded", "failed"}
        while time.monotonic() < deadline and any(
                store.get(task["task_id"])["status"] not in terminal for task in tasks):
            time.sleep(.01)
    finally:
        worker.close()

    assert len(seen) == 2, {"errors": errors,
                            "tasks": [(store.get(task["task_id"])["status"],
                                       store.get(task["task_id"])["error_type"]) for task in tasks]}
    assert len({row[0] for row in seen}) == 2
    assert len({row[1] for row in seen}) == 2
    assert len({row[2] for row in seen}) == 2
    assert all(not row[1].exists() for row in seen)
    statuses = {store.get(task["task_id"])["status"] for task in tasks}
    assert statuses == {"failed", "succeeded"}
    success_task = next(task for task in tasks if store.get(task["task_id"])["status"] == "succeeded")
    receipt = json.loads((artifacts / success_task["task_id"] / "pr-dry-run.json").read_text())
    assert receipt["provider"] == "mock_github"
    assert receipt["external_api_calls"] == receipt["external_writes"] == 0
