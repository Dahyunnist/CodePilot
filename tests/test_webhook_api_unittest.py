"""Standard-library unittest coverage for the FastAPI webhook ASGI routes."""

import hashlib
import hmac
import json
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from fastapi import HTTPException

from codepilot.pr_artifact import MockGitHubAPIClient
from codepilot.webhook import TaskStore
from server.app import create_app
from codepilot.webhook_runner import GitHubTaskRunner
from codepilot.webhook_worker import TaskWorker


class WebhookApiContractTests(unittest.TestCase):
    def setUp(self):
        temp_directory = tempfile.TemporaryDirectory(prefix="webhook-api-unittest-")
        self.addCleanup(temp_directory.cleanup)
        repo = Path(temp_directory.name)
        self.repo = repo / "repo"
        self.repo.mkdir()
        self.secret = "synthetic-test-secret"
        self.store = TaskStore(repo / "tasks.sqlite")
        self.app = create_app(secret=self.secret, task_store=self.store,
                              repositories={"example/repo": self.repo})
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()

    def _request(self, delivery="delivery-1", repository="example/repo", signature_override=None):
        body = json.dumps({
            "action": "opened",
            "repository": {"full_name": repository},
            "issue": {"title": "synthetic issue", "body": "offline contract test"},
        }).encode("utf-8")
        signature = "sha256=" + hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()
        headers = {
            "X-Hub-Signature-256": signature_override or signature,
            "X-GitHub-Delivery": delivery,
            "X-GitHub-Event": "issues",
        }
        return self.client.post("/webhooks/github", content=body, headers=headers)

    def test_signature_success_and_delivery_idempotency(self):
        first = self._request()
        duplicate = self._request()
        self.assertEqual(first.status_code, 202)
        self.assertTrue(first.json()["accepted"])
        self.assertEqual(duplicate.status_code, 202)
        self.assertTrue(duplicate.json()["duplicate_delivery"])
        self.assertEqual(first.json()["task"]["task_id"], duplicate.json()["task"]["task_id"])

    def test_signature_failure_is_unauthorized(self):
        response = self._request(signature_override="sha256=" + "0" * 64)
        self.assertEqual(response.status_code, 401)

    def test_non_allowlisted_repository_is_forbidden(self):
        response = self._request(delivery="delivery-other", repository="outside/repo")
        self.assertEqual(response.status_code, 403)

    def test_task_status_and_worker_default_closed(self):
        self.assertIsNone(self.app.state.worker)
        accepted = self._request(delivery="delivery-status")
        task_id = accepted.json()["task"]["task_id"]
        status = self.client.get(f"/tasks/{task_id}")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()["status"], "queued")
        self.assertIsNone(self.app.state.worker)

    def test_malformed_failed_ci_event_returns_400_without_enqueue(self):
        body = json.dumps({"action": "completed", "repository": {"full_name": "example/repo"},
                           "check_run": "malformed"}).encode("utf-8")
        signature = "sha256=" + hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()

        async def stream():
            yield body

        request = SimpleNamespace(stream=stream, headers={
            "content-length": str(len(body)), "x-hub-signature-256": signature,
            "x-github-delivery": "malformed-ci", "x-github-event": "check_run"})
        route = next(route.endpoint for route in self.app.routes if route.path == "/webhooks/github")
        coroutine = route(request)
        try:
            coroutine.send(None)
        except StopIteration:
            self.fail("expected malformed event to return HTTP 400")
        except HTTPException as error:
            self.assertEqual(error.status_code, 400)
        else:
            self.fail("route unexpectedly yielded for I/O")

        with self.store._connect() as connection:
            count = connection.execute("SELECT COUNT(*) FROM webhook_tasks").fetchone()[0]
        self.assertEqual(count, 0)

    def test_signed_webhook_runs_real_runner_with_injected_mock_pr_client(self):
        subprocess.run(["git", "init", str(self.repo)], check=True, capture_output=True)
        (self.repo / "module.py").write_text("value = 1\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "module.py"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=Test", "-c",
                        "user.email=test@example.invalid", "commit", "-m", "base"],
                       check=True, capture_output=True)
        mock_calls = []

        class RecordingMockClient(MockGitHubAPIClient):
            def create_pull_request(self, *, title, body):
                mock_calls.append((title, body))
                return super().create_pull_request(title=title, body=body)

        runner = GitHubTaskRunner(
            {"example/repo": self.repo}, test_commands={"example/repo": "python -m pytest -q"},
            workspace_root=self.repo.parent / "worktrees", reports_root=self.repo.parent / "reports",
            github_client=RecordingMockClient())
        cli_commands = []

        def mock_cli_run(args, **kwargs):
            if isinstance(args, list) and len(args) >= 3 and args[0] == sys.executable \
                    and args[1:3] == ["-m", "codepilot"]:
                cli_commands.append(args)
                workspace = Path(args[args.index("--repo") + 1])
                (workspace / "module.py").write_text("value = 2\n", encoding="utf-8")
                result_path = Path(args[args.index("--result-json") + 1])
                result_path.write_text(json.dumps({
                    "schema_version": 1,
                    "status": "success",
                    "failure_type": None,
                    "steps": 2,
                    "tokens": 21,
                    "elapsed_ms": 15,
                    "test": {"passed": True, "exit_code": 0,
                             "elapsed_ms": 15, "error_type": None},
                    "agent_diagnosis": "synthetic diagnosis",
                }), encoding="utf-8")
                return SimpleNamespace(returncode=0,
                                       stdout="localized CLI text must not be parsed", stderr="")
            return original_module_run(args, **kwargs)

        import codepilot.webhook_runner as runner_module
        original_module_run = runner_module.subprocess.run
        runner_module.subprocess.run = mock_cli_run
        try:
            body = json.dumps({"action": "opened", "repository": {"full_name": "example/repo"},
                               "issue": {"title": "synthetic change", "body": "change module"}}).encode()
            signature = "sha256=" + hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()

            async def stream():
                yield body

            request = SimpleNamespace(stream=stream, headers={
                "content-length": str(len(body)), "x-hub-signature-256": signature,
                "x-github-delivery": "runner-delivery", "x-github-event": "issues"})
            route = next(route.endpoint for route in self.app.routes if route.path == "/webhooks/github")
            coroutine = route(request)
            try:
                coroutine.send(None)
            except StopIteration as completed:
                accepted = completed.value
            else:
                self.fail("webhook route unexpectedly yielded for I/O")
            self.assertTrue(accepted["accepted"])

            worker = TaskWorker(self.store, runner, workers=1)
            try:
                self.assertTrue(worker.run_once())
                task_id = accepted["task"]["task_id"]
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and self.store.get(task_id)["status"] == "running":
                    time.sleep(.01)
                record = self.store.get(task_id)
            finally:
                worker.close()
        finally:
            runner_module.subprocess.run = original_module_run

        self.assertEqual(record["status"], "succeeded")
        self.assertEqual(record["result"]["status"], "ready_for_review")
        self.assertEqual(len(cli_commands), 1)
        command = cli_commands[0]
        self.assertIn("--result-json", command)
        self.assertEqual(command[command.index("--execution") + 1], "docker")
        self.assertEqual(command[command.index("--docker-image") + 1], "codepilot-runner:0.1")
        self.assertIn("--apply-to-repo", command)
        self.assertEqual(len(mock_calls), 1)
        artifact = Path(record["result"]["artifact_dir"])
        summary = (artifact / "PR_SUMMARY.md").read_text(encoding="utf-8")
        patch = (artifact / "changes.patch").read_text(encoding="utf-8")
        receipt = json.loads((artifact / "pr-dry-run.json").read_text(encoding="utf-8"))
        self.assertIn("Files: module.py", summary)
        self.assertIn("Root cause: not_recorded", summary)
        self.assertIn("Agent diagnosis (unverified): synthetic diagnosis", summary)
        self.assertIn("Docker test exit code: 0", summary)
        self.assertIn("No automatic merge", summary)
        self.assertIn("-value = 1", patch)
        self.assertIn("+value = 2", patch)
        self.assertEqual(mock_calls[0][0], f"CodePilot task {record['task_id']}")
        self.assertNotIn(self.secret, mock_calls[0][1])
        self.assertEqual(receipt["provider"], "mock_github")
        self.assertEqual(receipt["external_api_calls"], 0)
        self.assertEqual(receipt["external_writes"], 0)
        self.assertFalse(any("token" in key.casefold() for key in receipt))
        self.assertFalse((self.repo.parent / "worktrees" / record["task_id"]).exists())


if __name__ == "__main__":
    unittest.main()
