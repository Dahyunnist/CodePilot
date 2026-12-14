"""SQLite-backed, idempotent task queue for signed GitHub webhooks."""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, AsyncIterable, Iterator


MAX_PAYLOAD_BYTES = 256_000
MAX_TASK_CHARS = 20_000
DEFAULT_MAX_PENDING_TASKS = 1_000
MAX_PENDING_TASKS_LIMIT = 1_000_000


class TaskQueueFullError(RuntimeError):
    """Raised when the durable queue reached its configured pending-task limit."""


class WebhookPayloadTooLarge(ValueError):
    """The declared or streamed webhook payload exceeds its bound."""


async def read_bounded_webhook_body(stream: AsyncIterable[bytes], content_length: str | None,
                                    *, limit: int = MAX_PAYLOAD_BYTES) -> bytes:
    """Validate Content-Length, then read a body whose size must match it and stay bounded."""
    if content_length is None or not content_length.isascii() or not content_length.isdecimal():
        raise ValueError("missing or invalid content length")
    declared_length = int(content_length)
    if declared_length > limit:
        raise WebhookPayloadTooLarge("webhook payload too large")

    body = bytearray()
    async for chunk in stream:
        if len(body) + len(chunk) > limit:
            raise WebhookPayloadTooLarge("webhook payload too large")
        body.extend(chunk)
    if len(body) != declared_length:
        raise ValueError("content length does not match received body")
    return bytes(body)


def verify_github_signature(secret: str, body: bytes, signature: str | None) -> bool:
    if not secret or not isinstance(signature, str) or not signature.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def task_from_github_event(event: str, payload: dict[str, Any]) -> tuple[str, str] | None:
    """Return a bounded task request for supported GitHub events, else ignore it."""
    action = payload.get("action")
    issue = payload.get("issue") or payload.get("pull_request")
    title = issue.get("title", "") if isinstance(issue, dict) else ""
    body = issue.get("body", "") if isinstance(issue, dict) else ""
    if event == "issues" and action in {"opened", "reopened"}:
        pass
    elif event == "pull_request" and action in {"opened", "reopened", "synchronize"}:
        pass
    elif event == "check_run" and action == "completed":
        check = payload.get("check_run")
        if not isinstance(check, dict):
            raise ValueError("invalid check_run payload")
        if check.get("conclusion") != "failure":
            return None
        name = check.get("name", "unnamed check")
        output = check.get("output")
        if output is None:
            output = {}
        if not isinstance(name, str) or not isinstance(output, dict):
            raise ValueError("invalid check_run payload")
        summary = output.get("summary", "")
        if summary is None:
            summary = ""
        if not isinstance(summary, str):
            raise ValueError("invalid check_run payload")
        title = "CI failed: " + name[:180]
        body = summary
    elif event == "check_suite" and action == "completed":
        suite = payload.get("check_suite")
        if not isinstance(suite, dict):
            raise ValueError("invalid check_suite payload")
        if suite.get("conclusion") != "failure":
            return None
        branch = suite.get("head_branch", "")
        if branch is None:
            branch = ""
        if not isinstance(branch, str):
            raise ValueError("invalid check_suite payload")
        title = "CI suite failed"
        body = branch
    else:
        return None
    instruction = f"GitHub event: {event}/{action}\nTitle: {title}\nDetails:\n{body}".strip()
    instruction = instruction[:MAX_TASK_CHARS]
    if len(instruction) < 12:
        raise ValueError("GitHub event does not contain a usable task description")
    return instruction, str(event)


class TaskStore:
    def __init__(self, path: Path, *, max_pending_tasks: int = DEFAULT_MAX_PENDING_TASKS):
        if (isinstance(max_pending_tasks, bool) or not isinstance(max_pending_tasks, int)
                or not 1 <= max_pending_tasks <= MAX_PENDING_TASKS_LIMIT):
            raise ValueError("max_pending_tasks must be between 1 and 1000000")
        self.path = path.resolve()
        self.max_pending_tasks = max_pending_tasks
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS webhook_tasks (
                task_id TEXT PRIMARY KEY, delivery_id TEXT NOT NULL UNIQUE, event TEXT NOT NULL,
                repository TEXT NOT NULL, instruction TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','failed')),
                created_at REAL NOT NULL, updated_at REAL NOT NULL,
                result_json TEXT, error_type TEXT
            )""")
            connection.execute("CREATE INDEX IF NOT EXISTS idx_webhook_tasks_status ON webhook_tasks(status,created_at)")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10, isolation_level="IMMEDIATE")
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout=10000")
            connection.execute("PRAGMA journal_mode=WAL")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def enqueue(self, *, delivery_id: str, event: str, repository: str,
                instruction: str) -> tuple[dict[str, Any], bool]:
        if not delivery_id or len(delivery_id) > 200 or not repository or len(repository) > 300:
            raise ValueError("invalid delivery or repository identity")
        if not instruction or len(instruction) > MAX_TASK_CHARS:
            raise ValueError("task instruction exceeds the size limit")
        now = time.time()
        with self._connect() as connection:
            # Serialize duplicate lookup, capacity check, and insert across processes.
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute("SELECT * FROM webhook_tasks WHERE delivery_id=?",
                                          (delivery_id,)).fetchone()
            if existing:
                return self._row(existing), False
            queued = connection.execute(
                "SELECT COUNT(*) FROM webhook_tasks WHERE status='queued'"
            ).fetchone()[0]
            if queued >= self.max_pending_tasks:
                raise TaskQueueFullError("webhook task queue is full")
            task_id = uuid.uuid4().hex
            try:
                connection.execute("INSERT INTO webhook_tasks(task_id,delivery_id,event,repository,instruction,status,created_at,updated_at) "
                                   "VALUES(?,?,?,?,?,'queued',?,?)",
                                   (task_id, delivery_id, event, repository, instruction, now, now))
            except sqlite3.IntegrityError:
                existing = connection.execute("SELECT * FROM webhook_tasks WHERE delivery_id=?",
                                              (delivery_id,)).fetchone()
                if existing:
                    return self._row(existing), False
                raise
            row = connection.execute("SELECT * FROM webhook_tasks WHERE task_id=?", (task_id,)).fetchone()
            return self._row(row), True

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM webhook_tasks WHERE task_id=?", (task_id,)).fetchone()
            return self._row(row) if row else None

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        result = json.loads(row["result_json"]) if row["result_json"] else None
        status = row["status"]
        if status == "running" and result:
            status = result["status"]
        return {"task_id": row["task_id"], "delivery_id": row["delivery_id"],
                "event": row["event"], "repository": row["repository"],
                "status": status, "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "result": result,
                "error_type": row["error_type"]}

    def claim_next(self) -> dict[str, Any] | None:
        now = time.time()
        with self._connect() as connection:
            row = connection.execute("SELECT task_id FROM webhook_tasks WHERE status='queued' ORDER BY created_at LIMIT 1").fetchone()
            if not row:
                return None
            changed = connection.execute("UPDATE webhook_tasks SET status='running',updated_at=? WHERE task_id=? AND status='queued'",
                                         (now, row["task_id"])).rowcount
            if not changed:
                return None
            claimed = connection.execute("SELECT * FROM webhook_tasks WHERE task_id=?", (row["task_id"],)).fetchone()
            task = self._row(claimed)
            task["instruction"] = claimed["instruction"]
            return task

    def requeue_stale_running(self, *, older_than_seconds: float = 3600) -> int:
        """Recover tasks left running by a worker process that exited without finishing."""
        if older_than_seconds < 60:
            raise ValueError("stale task threshold must be at least 60 seconds")
        cutoff = time.time() - older_than_seconds
        with self._connect() as connection:
            return connection.execute(
                "UPDATE webhook_tasks SET status='queued',updated_at=?,error_type=NULL "
                "WHERE status='running' AND result_json IS NULL AND updated_at<?",
                (time.time(), cutoff),
            ).rowcount

    def claim_approval(self, task_id: str) -> dict[str, Any]:
        """Reserve a local decision once. Interrupted decisions require manual review."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM webhook_tasks WHERE task_id=?", (task_id,)).fetchone()
            if not row or self._row(row)["status"] != "needs_approval":
                raise ValueError("no pending approval")
            task = self._row(row)
            task["instruction"] = row["instruction"]
            marker = dict(task["result"], status="deciding")
            connection.execute("UPDATE webhook_tasks SET result_json=? WHERE task_id=?",
                               (json.dumps(marker), task_id))
            return task

    def finish_approval(self, task_id: str, result: dict[str, Any]) -> None:
        status = "succeeded" if result["status"] == "ready_for_review" else "failed"
        with self._connect() as connection:
            changed = connection.execute(
                "UPDATE webhook_tasks SET status=?,updated_at=?,result_json=? "
                "WHERE task_id=? AND status='running' AND json_extract(result_json,'$.status')='deciding'",
                (status, time.time(), json.dumps(result), task_id))
            if changed.rowcount != 1:
                raise ValueError("approval not claimed")

    def finish(self, task_id: str, *, result: dict[str, Any] | None = None,
               error_type: str | None = None) -> None:
        if (result is None) == (error_type is None):
            raise ValueError("provide exactly one of result or error_type")
        outcome = (result or {}).get("status")
        status = "succeeded" if result is not None else "failed"
        if outcome == "needs_approval":
            status = "running"  # Legacy CHECK constraint. Non-null result freezes the lease.
        elif outcome in {"not_ready", "timeout", "failed", "rejected"}:
            status = "failed"
            error_type = outcome
        with self._connect() as connection:
            changed = connection.execute("UPDATE webhook_tasks SET status=?,updated_at=?,result_json=?,error_type=? "
                                         "WHERE task_id=? AND status='running' AND result_json IS NULL",
                                         (status, time.time(), json.dumps(result) if result is not None else None,
                                          error_type, task_id)).rowcount
            if changed != 1:
                raise ValueError("task is not in running state")
