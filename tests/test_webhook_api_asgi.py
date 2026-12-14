"""In-memory ASGI contract for webhook concurrency and worker saturation."""

import asyncio
import hashlib
import hmac
import json
import os
import queue
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import httpx

from codepilot.webhook import TaskStore
from codepilot.webhook_worker import TaskWorker
from server.app import app_from_environment, create_app


class WebhookAsgiConcurrencyTests(unittest.TestCase):
    def test_app_reads_pending_queue_limit_from_environment(self):
        temp_directory = tempfile.TemporaryDirectory(prefix="webhook-asgi-config-")
        self.addCleanup(temp_directory.cleanup)
        temp_dir = Path(temp_directory.name)
        repository = temp_dir / "repo"
        repository.mkdir()
        environment = {
            "CODEPILOT_GITHUB_WEBHOOK_SECRET": "config-test-secret",
            "CODEPILOT_TASK_DB": str(temp_dir / "tasks.sqlite"),
            "CODEPILOT_REPOSITORY_ALLOWLIST": json.dumps({"example/repo": str(repository)}),
            "CODEPILOT_MAX_PENDING_TASKS": "2",
            "CODEPILOT_ENABLE_WEBHOOK_WORKERS": "0",
        }
        # Restoring the entire Windows environment can discard empty Git config values.
        from contextlib import ExitStack
        with ExitStack() as stack:
            for key, value in environment.items():
                previous = os.environ.get(key)
                if previous is None:
                    stack.callback(os.environ.pop, key, None)
                else:
                    stack.callback(os.environ.__setitem__, key, previous)
                os.environ[key] = value
            app = app_from_environment()
        self.assertEqual(app.state.task_store.max_pending_tasks, 2)
        self.assertIsNone(app.state.worker)

    def test_concurrent_webhooks_keep_tasks_when_worker_slots_are_full(self):
        temp_directory = tempfile.TemporaryDirectory(prefix="webhook-asgi-")
        self.addCleanup(temp_directory.cleanup)
        temp_dir = Path(temp_directory.name)
        repository = temp_dir / "repo"
        repository.mkdir()
        secret = "asgi-synthetic-secret"
        store = TaskStore(temp_dir / "tasks.sqlite")
        started: queue.Queue[str] = queue.Queue()
        release = threading.Event()

        def handler(task):
            started.put(task["task_id"])
            if not release.wait(timeout=5):
                raise TimeoutError("synthetic handler release timed out")
            return {"completed": True}

        worker = TaskWorker(store, handler, workers=2)
        app = create_app(secret=secret, task_store=store,
                         repositories={"example/repo": repository}, worker=worker)
        transport = httpx.ASGITransport(app=app)

        async def scenario():
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                payloads = []
                for index in range(3):
                    payload = {
                        "action": "opened",
                        "repository": {"full_name": "example/repo"},
                        "issue": {"title": f"synthetic task {index}", "body": "ASGI contract"},
                    }
                    body = json.dumps(payload).encode("utf-8")
                    signature = "sha256=" + hmac.new(
                        secret.encode("utf-8"), body, hashlib.sha256
                    ).hexdigest()
                    payloads.append((body, signature, f"asgi-delivery-{index}"))

                invalid_body, _, invalid_delivery = payloads[0]
                invalid = await client.post(
                    "/webhooks/github",
                    content=invalid_body,
                    headers={
                        "X-Hub-Signature-256": "sha256=" + "0" * 64,
                        "X-GitHub-Delivery": invalid_delivery,
                        "X-GitHub-Event": "issues",
                    },
                )
                self.assertEqual(invalid.status_code, 401)

                async def submit(item):
                    body, signature, delivery = item
                    return await client.post(
                        "/webhooks/github",
                        content=body,
                        headers={
                            "X-Hub-Signature-256": signature,
                            "X-GitHub-Delivery": delivery,
                            "X-GitHub-Event": "issues",
                        },
                    )

                responses = await asyncio.gather(*(submit(item) for item in payloads))
                self.assertEqual([response.status_code for response in responses], [202, 202, 202])
                accepted = [response.json() for response in responses]
                self.assertTrue(all(result["accepted"] for result in accepted))
                task_ids = [result["task"]["task_id"] for result in accepted]
                self.assertEqual(len(set(task_ids)), 3)

                # Fill both worker slots. The third accepted task must stay durable and queued.
                self.assertTrue(worker.run_once())
                self.assertTrue(worker.run_once())
                self.assertEqual({started.get(timeout=2), started.get(timeout=2)}, set(task_ids[:2]))
                self.assertFalse(worker.run_once())

                statuses = []
                for task_id in task_ids:
                    response = await client.get(f"/tasks/{task_id}")
                    self.assertEqual(response.status_code, 200)
                    statuses.append(response.json()["status"])
                self.assertEqual(statuses.count("running"), 2)
                self.assertEqual(statuses.count("queued"), 1)
                return task_ids

        try:
            task_ids = asyncio.run(scenario())
        finally:
            release.set()
            worker.close()

        final_statuses = [store.get(task_id)["status"] for task_id in task_ids]
        self.assertEqual(final_statuses.count("succeeded"), 2)
        self.assertEqual(final_statuses.count("queued"), 1)

    def test_full_queue_returns_retryable_429_and_accepts_after_slot_is_claimed(self):
        temp_directory = tempfile.TemporaryDirectory(prefix="webhook-asgi-full-")
        self.addCleanup(temp_directory.cleanup)
        temp_dir = Path(temp_directory.name)
        repository = temp_dir / "repo"
        repository.mkdir()
        secret = "asgi-capacity-secret"
        store = TaskStore(temp_dir / "tasks.sqlite", max_pending_tasks=1)
        existing, _ = store.enqueue(
            delivery_id="already-queued", event="issues", repository="example/repo",
            instruction="synthetic task occupying queue")
        app = create_app(secret=secret, task_store=store,
                         repositories={"example/repo": repository})
        transport = httpx.ASGITransport(app=app)

        payload = {
            "action": "opened",
            "repository": {"full_name": "example/repo"},
            "issue": {"title": "retry after full", "body": "synthetic capacity check"},
        }
        body = json.dumps(payload).encode("utf-8")
        signature = "sha256=" + hmac.new(
            secret.encode("utf-8"), body, hashlib.sha256
        ).hexdigest()
        headers = {
            "X-Hub-Signature-256": signature,
            "X-GitHub-Delivery": "retry-after-capacity",
            "X-GitHub-Event": "issues",
        }

        async def scenario():
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                full = await client.post("/webhooks/github", content=body, headers=headers)
                self.assertEqual(full.status_code, 429)
                self.assertEqual(full.headers.get("retry-after"), "1")
                self.assertEqual(store.get(existing["task_id"])["status"], "queued")

                claimed = store.claim_next()
                self.assertEqual(claimed["task_id"], existing["task_id"])
                retried = await client.post("/webhooks/github", content=body, headers=headers)
                self.assertEqual(retried.status_code, 202)
                self.assertTrue(retried.json()["accepted"])
                status = await client.get(f"/tasks/{retried.json()['task']['task_id']}")
                self.assertEqual(status.status_code, 200)
                self.assertEqual(status.json()["status"], "queued")

        asyncio.run(scenario())
