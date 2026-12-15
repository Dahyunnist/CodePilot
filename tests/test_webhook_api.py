import hashlib
import hmac
import json
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from codepilot.webhook import MAX_PAYLOAD_BYTES, TaskStore
from codepilot.pr_artifact import build_pr_summary
from codepilot.tools.execute import build_docker_command
from codepilot.webhook_worker import TaskWorker
from codepilot.webhook_runner import GitWorktreeManager
from server.app import create_app


def run_immediate_coroutine(coroutine):
    """Drive route coroutines whose only await is an in-memory body reader."""
    try:
        coroutine.send(None)
    except StopIteration as completed:
        return completed.value
    raise AssertionError("route unexpectedly yielded for I/O")


def test_signed_github_webhook_enqueues_idempotently_and_status_is_readable(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    store = TaskStore(tmp_path / "tasks.sqlite")
    app = create_app(secret="synthetic-secret", task_store=store,
                     repositories={"example/repo": repo})
    payload = {"action": "opened", "repository": {"full_name": "example/repo"},
               "issue": {"title": "synthetic bug", "body": "Fix the deterministic fixture."}}
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(b"synthetic-secret", body, hashlib.sha256).hexdigest()
    headers = {"X-Hub-Signature-256": signature, "X-GitHub-Delivery": "delivery-1",
               "X-GitHub-Event": "issues", "Content-Type": "application/json"}
    webhook = next(route.endpoint for route in app.routes if route.path == "/webhooks/github")
    task_status = next(route.endpoint for route in app.routes if route.path == "/tasks/{task_id}")

    def request(request_headers):
        async def stream():
            yield body
        normalized = {key.lower(): value for key, value in request_headers.items()}
        normalized.setdefault("content-length", str(len(body)))
        return SimpleNamespace(headers=normalized, stream=stream)

    with pytest.raises(HTTPException) as rejected:
        run_immediate_coroutine(webhook(request({**headers, "X-Hub-Signature-256": "sha256=" + "0" * 64})))
    assert rejected.value.status_code == 401
    first = run_immediate_coroutine(webhook(request(headers)))
    duplicate = run_immediate_coroutine(webhook(request(headers)))
    assert first["task"]["task_id"] == duplicate["task"]["task_id"]
    assert duplicate["duplicate_delivery"] is True
    assert run_immediate_coroutine(task_status(first["task"]["task_id"]))["status"] == "queued"


def test_webhook_rejects_non_allowlisted_repository(tmp_path):
    allowed = tmp_path / "allowed"
    other = tmp_path / "other"
    allowed.mkdir()
    other.mkdir()
    app = create_app(secret="secret", task_store=TaskStore(tmp_path / "tasks.sqlite"),
                     repositories={"example/allowed": allowed})
    payload = {"action": "opened", "repository": {"full_name": "example/other"},
               "issue": {"title": "synthetic", "body": "synthetic"}}
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    webhook = next(route.endpoint for route in app.routes if route.path == "/webhooks/github")
    async def stream():
        yield body
    request = SimpleNamespace(stream=stream, headers={
        "content-length": str(len(body)),
        "x-hub-signature-256": signature,
        "x-github-delivery": "delivery-x", "x-github-event": "issues"})
    with pytest.raises(HTTPException) as rejected:
        run_immediate_coroutine(webhook(request))
    assert rejected.value.status_code == 403


def test_malformed_failed_ci_event_returns_400_without_enqueue(tmp_path):
    store = TaskStore(tmp_path / "tasks.sqlite")
    app = create_app(secret="synthetic-secret", task_store=store,
                     repositories={"example/repo": tmp_path})
    route = next(route.endpoint for route in app.routes if route.path == "/webhooks/github")
    body = json.dumps({"action": "completed", "repository": {"full_name": "example/repo"},
                       "check_run": "malformed"}).encode()
    signature = "sha256=" + hmac.new(b"synthetic-secret", body, hashlib.sha256).hexdigest()

    async def stream():
        yield body

    request = SimpleNamespace(stream=stream, headers={
        "content-length": str(len(body)), "x-hub-signature-256": signature,
        "x-github-delivery": "malformed-ci", "x-github-event": "check_run"})
    with pytest.raises(HTTPException) as rejected:
        run_immediate_coroutine(route(request))
    assert rejected.value.status_code == 400
    with store._connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM webhook_tasks").fetchone()[0] == 0


def test_webhook_rejects_oversized_chunk_before_json_or_queue_write(tmp_path):
    store = TaskStore(tmp_path / "tasks.sqlite")
    app = create_app(secret="secret", task_store=store, repositories={"example/repo": tmp_path})
    webhook = next(route.endpoint for route in app.routes if route.path == "/webhooks/github")
    async def oversized_stream():
        yield b"x" * (MAX_PAYLOAD_BYTES + 1)
    request = SimpleNamespace(headers={"content-length": "0"}, stream=oversized_stream)
    with pytest.raises(HTTPException) as rejected:
        run_immediate_coroutine(webhook(request))
    assert rejected.value.status_code == 413
    with store._connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM webhook_tasks").fetchone()[0] == 0


def test_signed_duplicate_webhook_runs_mock_worker_and_writes_dry_run_receipt(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    subprocess.run(["git", "init", str(source)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.name=Test", "-c",
                    "user.email=test@example.invalid", "commit", "--allow-empty", "-m", "base"],
                   check=True, capture_output=True)
    (source / "module.py").write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(source), "add", "module.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.name=Test", "-c",
                    "user.email=test@example.invalid", "commit", "-m", "module"],
                   check=True, capture_output=True)
    store = TaskStore(tmp_path / "tasks.sqlite")
    artifacts = tmp_path / "artifacts"

    def mock_runner(task):
        (source / "module.py").write_text("value = 2\n", encoding="utf-8")
        output_dir = artifacts / task["task_id"]
        return build_pr_summary(source, task_id=task["task_id"], instruction=task["instruction"],
                                exit_code=0, output_dir=output_dir)

    app = create_app(secret="synthetic-secret", task_store=store,
                     repositories={"example/repo": source})
    route = next(route.endpoint for route in app.routes if route.path == "/webhooks/github")
    payload = {"action": "opened", "repository": {"full_name": "example/repo"},
               "issue": {"title": "synthetic fix", "body": "change value"}}
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(b"synthetic-secret", body, hashlib.sha256).hexdigest()

    def request():
        async def stream():
            yield body
        return SimpleNamespace(stream=stream, headers={
            "content-length": str(len(body)), "x-hub-signature-256": signature,
            "x-github-delivery": "integration-delivery", "x-github-event": "issues"})

    accepted = run_immediate_coroutine(route(request()))
    duplicate = run_immediate_coroutine(route(request()))
    assert accepted["accepted"] and duplicate["duplicate_delivery"]
    assert accepted["task"]["task_id"] == duplicate["task"]["task_id"]

    worker = TaskWorker(store, mock_runner, workers=1)
    try:
        assert worker.run_once()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and store.get(accepted["task"]["task_id"])["status"] == "running":
            time.sleep(.01)
        assert store.get(accepted["task"]["task_id"])["status"] == "succeeded"
    finally:
        worker.close()
    receipt = json.loads((artifacts / accepted["task"]["task_id"] / "pr-dry-run.json").read_text())
    assert receipt["provider"] == "mock_github"
    assert receipt["external_api_calls"] == 0
    assert receipt["external_writes"] == 0


def test_two_signed_webhooks_run_isolated_mock_tasks_concurrently(tmp_path):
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
        while time.monotonic() < deadline and any(
                store.get(task["task_id"])["status"] == "running" for task in tasks):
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
