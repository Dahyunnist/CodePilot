"""Optional FastAPI GitHub webhook and task-status service."""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Mapping

from fastapi import FastAPI, HTTPException, Request

from codepilot.webhook import (
    DEFAULT_MAX_PENDING_TASKS,
    TaskStore,
    TaskQueueFullError,
    WebhookPayloadTooLarge,
    read_bounded_webhook_body,
    task_from_github_event,
    verify_github_signature,
)
from codepilot.webhook_worker import TaskWorker


def create_app(*, secret: str, task_store: TaskStore,
               repositories: Mapping[str, Path], worker: TaskWorker | None = None) -> FastAPI:
    """Create an app with an explicit repository allowlist and durable task store."""
    if not secret:
        raise ValueError("GitHub webhook secret is required")
    allowed = {name: path.resolve(strict=True) for name, path in repositories.items()}
    if not allowed:
        raise ValueError("at least one local repository must be allowlisted")
    @asynccontextmanager
    async def lifespan(_app):
        if worker:
            worker.start()
        try:
            yield
        finally:
            if worker:
                worker.close()

    app = FastAPI(title="CodePilot task service", version="1", lifespan=lifespan)

    @app.post("/webhooks/github", status_code=202)
    async def github_webhook(request: Request):
        try:
            body = await read_bounded_webhook_body(
                request.stream(), request.headers.get("content-length"))
        except WebhookPayloadTooLarge:
            raise HTTPException(413, "webhook payload too large") from None
        except ValueError:
            raise HTTPException(400, "invalid content length") from None
        if not verify_github_signature(secret, body, request.headers.get("x-hub-signature-256")):
            raise HTTPException(401, "invalid webhook signature")
        delivery = request.headers.get("x-github-delivery", "")
        event = request.headers.get("x-github-event", "")
        if not delivery or len(delivery) > 200:
            raise HTTPException(400, "missing or invalid delivery id")
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise HTTPException(400, "invalid JSON") from None
        if not isinstance(payload, dict):
            raise HTTPException(400, "payload must be an object")
        repository = payload.get("repository") or {}
        repo_name = repository.get("full_name") if isinstance(repository, dict) else None
        if not isinstance(repo_name, str) or repo_name not in allowed:
            raise HTTPException(403, "repository is not allowlisted")
        try:
            task = task_from_github_event(event, payload)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        if task is None:
            return {"accepted": False, "reason": "event_ignored"}
        instruction, normalized_event = task
        try:
            record, created = task_store.enqueue(delivery_id=delivery, event=normalized_event,
                                                  repository=repo_name, instruction=instruction)
        except TaskQueueFullError:
            raise HTTPException(429, "task queue is full", headers={"Retry-After": "1"}) from None
        return {"accepted": True, "duplicate_delivery": not created, "task": record}

    @app.get("/tasks/{task_id}")
    async def task_status(task_id: str):
        task = task_store.get(task_id)
        if task is None:
            raise HTTPException(404, "task not found")
        return task

    app.state.repositories = allowed
    app.state.task_store = task_store
    app.state.worker = worker
    return app


def app_from_environment() -> FastAPI:
    secret = os.environ.get("CODEPILOT_GITHUB_WEBHOOK_SECRET", "")
    store_path = Path(os.environ.get("CODEPILOT_TASK_DB", "reports/webhook-tasks.sqlite"))
    try:
        max_pending_tasks = int(os.environ.get(
            "CODEPILOT_MAX_PENDING_TASKS", str(DEFAULT_MAX_PENDING_TASKS)))
    except ValueError:
        raise RuntimeError("CODEPILOT_MAX_PENDING_TASKS must be an integer") from None
    raw = os.environ.get("CODEPILOT_REPOSITORY_ALLOWLIST", "")
    try:
        repositories = json.loads(raw)
    except json.JSONDecodeError:
        raise RuntimeError("CODEPILOT_REPOSITORY_ALLOWLIST must be a JSON object") from None
    if not isinstance(repositories, dict):
        raise RuntimeError("CODEPILOT_REPOSITORY_ALLOWLIST must be a JSON object")
    repo_paths = {name: Path(path) for name, path in repositories.items()}
    store = TaskStore(store_path, max_pending_tasks=max_pending_tasks)
    worker = None
    if os.environ.get("CODEPILOT_ENABLE_WEBHOOK_WORKERS") == "1":
        from codepilot.webhook_runner import GitHubTaskRunner

        test_commands = json.loads(os.environ.get("CODEPILOT_TEST_COMMANDS", "{}"))
        if not isinstance(test_commands, dict) or set(test_commands) != set(repo_paths) or not all(
                isinstance(value, str) and value and len(value) <= 500 for value in test_commands.values()):
            raise RuntimeError("CODEPILOT_TEST_COMMANDS must map every allowlisted repo to a fixed command")
        runner = GitHubTaskRunner(
            repo_paths, test_commands=test_commands,
            workspace_root=Path(os.environ.get("CODEPILOT_WORKTREE_ROOT", ".tmp/webhook-worktrees")),
            reports_root=Path(os.environ.get("CODEPILOT_WEBHOOK_REPORTS", "reports")),
            docker_image=os.environ.get("CODEPILOT_DOCKER_IMAGE", "codepilot-runner:0.1"),
        )
        worker = TaskWorker(store, runner, workers=2)
    return create_app(secret=secret, task_store=store, repositories=repo_paths, worker=worker)


app = app_from_environment() if os.environ.get("CODEPILOT_GITHUB_WEBHOOK_SECRET") else None
