"""Bounded worker pool for durable webhook tasks."""

from __future__ import annotations

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable

from .webhook import TaskStore


class TaskWorker:
    def __init__(self, store: TaskStore, handler: Callable[[dict[str, Any]], dict[str, Any]],
                 *, workers: int = 2, poll_seconds: float = 0.2):
        if not 1 <= workers <= 8 or not 0.02 <= poll_seconds <= 5:
            raise ValueError("worker limits outside safe range")
        self.store, self.handler = store, handler
        # Leave five minutes beyond the handler timeout before recovering an orphan.
        handler_timeout = getattr(handler, "timeout_seconds", 1800)
        stale_after = max(3600, int(handler_timeout) + 300)
        self.recovered_tasks = store.requeue_stale_running(older_than_seconds=stale_after)
        self.poll_seconds = poll_seconds
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="codepilot-task")
        self._slots = threading.BoundedSemaphore(workers)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._futures: set[Future] = set()
        self._lock = threading.Lock()

    def run_once(self) -> bool:
        if not self._slots.acquire(blocking=False):
            return False
        task = self.store.claim_next()
        if task is None:
            self._slots.release()
            return False
        future = self._pool.submit(self._execute, task)
        with self._lock:
            self._futures.add(future)
        future.add_done_callback(self._done)
        return True

    def _execute(self, task: dict[str, Any]) -> None:
        try:
            result = self.handler(task)
            if not isinstance(result, dict):
                raise TypeError("task handler must return an object")
            self.store.finish(task["task_id"], result=result)
        except Exception as exc:
            self.store.finish(task["task_id"], error_type=type(exc).__name__)

    def _done(self, future: Future) -> None:
        with self._lock:
            self._futures.discard(future)
        self._slots.release()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._poll, name="codepilot-task-poller", daemon=True)
        self._thread.start()

    def _poll(self) -> None:
        while not self._stop.is_set():
            if not self.run_once():
                self._stop.wait(self.poll_seconds)

    def close(self, *, wait: bool = True) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._pool.shutdown(wait=wait, cancel_futures=not wait)
