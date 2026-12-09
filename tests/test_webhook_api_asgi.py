"""In-memory ASGI contract for webhook concurrency and worker saturation."""

import asyncio
import hashlib
import hmac
import json
import queue
import tempfile
import threading
import unittest
from pathlib import Path

import httpx

from codepilot.webhook import TaskStore
from codepilot.webhook_worker import TaskWorker
from server.app import create_app


class WebhookAsgiConcurrencyTests(unittest.TestCase):
    def test_concurrent_webhooks_keep_tasks_when_worker_slots_are_full(self):
        temp_root = Path(__file__).resolve().parents[1] / ".tmp"
        temp_root.mkdir(exist_ok=True)
        temp_dir = Path(tempfile.mkdtemp(prefix="webhook-asgi-", dir=temp_root))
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
