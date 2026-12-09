import hashlib
import hmac
import json
import subprocess
import threading
import time
import tempfile
import uuid
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from codepilot.pr_artifact import MockGitHubAPIClient, build_pr_summary
from codepilot.webhook import (
    DEFAULT_MAX_PENDING_TASKS,
    TaskQueueFullError,
    TaskStore,
    task_from_github_event,
    verify_github_signature,
)
from codepilot.webhook_runner import GitHubTaskRunner, GitWorktreeManager
from codepilot.webhook_worker import TaskWorker


def test_task_store_closes_every_sqlite_connection(tmp_path, monkeypatch):
    real_connect = sqlite3.connect
    tracked = []

    class TrackedConnection:
        def __init__(self, connection):
            self.connection = connection
            self.closed = False

        @property
        def row_factory(self):
            return self.connection.row_factory

        @row_factory.setter
        def row_factory(self, value):
            self.connection.row_factory = value

        def execute(self, *args, **kwargs):
            return self.connection.execute(*args, **kwargs)

        def commit(self):
            return self.connection.commit()

        def rollback(self):
            return self.connection.rollback()

        def close(self):
            self.closed = True
            return self.connection.close()

    def connect(*args, **kwargs):
        connection = TrackedConnection(real_connect(*args, **kwargs))
        tracked.append(connection)
        return connection

    monkeypatch.setattr("codepilot.webhook.sqlite3.connect", connect)
    store = TaskStore(tmp_path / "tracked.sqlite")
    task, _ = store.enqueue(delivery_id="tracked", event="issues", repository="org/repo",
                            instruction="synthetic database lifecycle test")
    assert store.get(task["task_id"])["status"] == "queued"
    assert tracked
    assert all(connection.closed for connection in tracked)


def test_github_signature_and_event_filtering():
    secret, body = "synthetic-secret", b'{"action":"opened"}'
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert verify_github_signature(secret, body, signature)
    assert not verify_github_signature(secret, body, "sha256=" + "0" * 64)
    assert task_from_github_event("issues", {"action": "opened", "issue": {
        "title": "Fix fixture", "body": "Synthetic issue body"}})[1] == "issues"
    assert task_from_github_event("check_run", {"action": "completed", "check_run": {
        "conclusion": "success"}}) is None


def test_failed_ci_events_become_bounded_tasks_and_malformed_shapes_reject():
    check_run = task_from_github_event("check_run", {"action": "completed", "check_run": {
        "name": "unit tests", "conclusion": "failure",
        "output": {"summary": "synthetic failing test"}}})
    check_suite = task_from_github_event("check_suite", {"action": "completed", "check_suite": {
        "conclusion": "failure", "head_branch": "feature/synthetic"}})

    assert check_run[1] == "check_run"
    assert "CI failed: unit tests" in check_run[0]
    assert "synthetic failing test" in check_run[0]
    assert check_suite[1] == "check_suite"
    assert "CI suite failed" in check_suite[0]

    import pytest
    for event, payload in (
        ("check_run", {"action": "completed", "check_run": "malformed"}),
        ("check_run", {"action": "completed", "check_run": {
            "conclusion": "failure", "output": "malformed"}}),
        ("check_suite", {"action": "completed", "check_suite": []}),
    ):
        with pytest.raises(ValueError, match="invalid"):
            task_from_github_event(event, payload)


def test_delivery_is_idempotent_and_two_workers_claim_distinct_tasks(tmp_path):
    store = TaskStore(tmp_path / "tasks.sqlite")
    first, created = store.enqueue(delivery_id="delivery-1", event="issues",
                                   repository="org/repo", instruction="synthetic fix 1")
    duplicate, created_again = store.enqueue(delivery_id="delivery-1", event="issues",
                                             repository="org/repo", instruction="synthetic fix 1")
    assert created and not created_again
    assert duplicate["task_id"] == first["task_id"]
    second, _ = store.enqueue(delivery_id="delivery-2", event="issues",
                              repository="org/repo", instruction="synthetic fix 2")
    barrier = threading.Barrier(2)
    seen = []

    def handler(task):
        barrier.wait(timeout=2)
        seen.append(task["task_id"])
        return {"isolated_task": task["task_id"]}

    worker = TaskWorker(store, handler, workers=2)
    assert worker.run_once()
    assert worker.run_once()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and len(seen) < 2:
        time.sleep(.01)
    worker.close()
    assert set(seen) == {first["task_id"], second["task_id"]}
    assert store.get(first["task_id"])["status"] == "succeeded"
    assert store.get(second["task_id"])["status"] == "succeeded"


def test_task_and_delivery_idempotency_survive_store_recreation(tmp_path):
    database = tmp_path / "persistent-tasks.sqlite"
    first_store = TaskStore(database)
    original, created = first_store.enqueue(
        delivery_id="persistent-delivery", event="issues", repository="org/repo",
        instruction="synthetic restart persistence check")
    assert created is True

    restarted_store = TaskStore(database)
    restored = restarted_store.get(original["task_id"])
    duplicate, duplicate_created = restarted_store.enqueue(
        delivery_id="persistent-delivery", event="issues", repository="org/repo",
        instruction="synthetic restart persistence check")

    assert restored["task_id"] == original["task_id"]
    assert restored["status"] == "queued"
    assert duplicate["task_id"] == original["task_id"]
    assert duplicate_created is False


def test_queue_capacity_is_bounded_under_concurrent_arrivals(tmp_path):
    store = TaskStore(tmp_path / "bounded-concurrent.sqlite", max_pending_tasks=3)

    def enqueue(index):
        try:
            task, created = store.enqueue(
                delivery_id=f"bounded-{index}", event="issues", repository="org/repo",
                instruction=f"synthetic queued task {index}")
            return "accepted", task["task_id"], created
        except TaskQueueFullError:
            return "full", None, False

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(enqueue, range(24)))

    assert sum(result[0] == "accepted" for result in results) == 3
    assert sum(result[0] == "full" for result in results) == 21
    assert sum(result[2] for result in results) == 3
    with store._connect() as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM webhook_tasks WHERE status='queued'"
        ).fetchone()[0] == 3


def test_full_queue_preserves_duplicates_and_accepts_after_claim(tmp_path):
    store = TaskStore(tmp_path / "bounded-release.sqlite", max_pending_tasks=1)
    original, created = store.enqueue(
        delivery_id="bounded-original", event="issues", repository="org/repo",
        instruction="synthetic original task")
    assert created is True

    duplicate, duplicate_created = store.enqueue(
        delivery_id="bounded-original", event="issues", repository="org/repo",
        instruction="synthetic original task")
    assert duplicate["task_id"] == original["task_id"]
    assert duplicate_created is False
    try:
        store.enqueue(delivery_id="bounded-overflow", event="issues", repository="org/repo",
                      instruction="synthetic overflow task")
    except TaskQueueFullError:
        pass
    else:
        raise AssertionError("full durable queue accepted a new delivery")

    claimed = store.claim_next()
    assert claimed["task_id"] == original["task_id"]
    replacement, replacement_created = store.enqueue(
        delivery_id="bounded-after-claim", event="issues", repository="org/repo",
        instruction="synthetic replacement task")
    assert replacement_created is True
    assert replacement["status"] == "queued"
    assert store.get(original["task_id"])["status"] == "running"


def test_queue_capacity_and_pending_rows_survive_store_restart(tmp_path):
    database = tmp_path / "bounded-restart.sqlite"
    first_store = TaskStore(database, max_pending_tasks=1)
    original, _ = first_store.enqueue(
        delivery_id="restart-original", event="issues", repository="org/repo",
        instruction="synthetic persisted task")

    restarted_store = TaskStore(database, max_pending_tasks=1)
    assert restarted_store.get(original["task_id"])["status"] == "queued"
    try:
        restarted_store.enqueue(delivery_id="restart-overflow", event="issues",
                                repository="org/repo", instruction="synthetic overflow")
    except TaskQueueFullError:
        pass
    else:
        raise AssertionError("queue limit was not applied after store restart")

    assert TaskStore(database).max_pending_tasks == DEFAULT_MAX_PENDING_TASKS
    claimed = restarted_store.claim_next()
    assert claimed["task_id"] == original["task_id"]
    accepted, created = restarted_store.enqueue(
        delivery_id="restart-after-claim", event="issues", repository="org/repo",
        instruction="synthetic after restart capacity release")
    assert created is True
    assert accepted["status"] == "queued"


def test_default_queue_capacity_remains_compatible(tmp_path):
    assert TaskStore(tmp_path / "default-capacity.sqlite").max_pending_tasks == 1_000


def test_concurrent_duplicate_deliveries_create_one_row(tmp_path):
    store = TaskStore(tmp_path / "concurrent.sqlite")
    def enqueue(_index):
        return store.enqueue(delivery_id="same-delivery", event="issues",
                             repository="org/repo", instruction="synthetic issue task")
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(enqueue, range(16)))
    assert sum(created for _task, created in results) == 1
    assert len({task["task_id"] for task, _created in results}) == 1


def test_worker_requeues_only_stale_orphaned_running_tasks(tmp_path):
    store = TaskStore(tmp_path / "recovery.sqlite")
    stale, _ = store.enqueue(delivery_id="stale-delivery", event="issues",
                             repository="org/repo", instruction="synthetic stale task")
    live, _ = store.enqueue(delivery_id="live-delivery", event="issues",
                             repository="org/repo", instruction="synthetic live task")
    assert store.claim_next()["task_id"] == stale["task_id"]
    assert store.claim_next()["task_id"] == live["task_id"]
    with store._connect() as connection:
        connection.execute("UPDATE webhook_tasks SET updated_at=? WHERE task_id=?",
                           (time.time() - 7200, stale["task_id"]))
    worker = TaskWorker(store, lambda _task: {"recovered": True}, workers=1)
    assert worker.recovered_tasks == 1
    assert store.get(stale["task_id"])["status"] == "queued"
    assert store.get(live["task_id"])["status"] == "running"
    worker.close()


def test_worker_marks_handler_failure_terminal(tmp_path):
    store = TaskStore(tmp_path / "handler-failure.sqlite")
    task, _ = store.enqueue(delivery_id="failed-delivery", event="issues",
                            repository="org/repo", instruction="synthetic task")
    worker = TaskWorker(store, lambda _task: (_ for _ in ()).throw(RuntimeError("synthetic")), workers=1)
    assert worker.run_once()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and store.get(task["task_id"])["status"] == "running":
        time.sleep(.01)
    worker.close()
    assert store.get(task["task_id"])["status"] == "failed"
    assert store.get(task["task_id"])["error_type"] == "RuntimeError"


def test_pr_artifact_builder_only_writes_local_dry_run(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "core.longpaths", "true"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "--allow-empty", "-m", "base"], check=True, capture_output=True)
    module = repo / "module.py"
    module.write_text("def repaired():\n    return False\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "module.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "-m", "module"], check=True, capture_output=True)
    module.write_text("def repaired():\n    return True\n", encoding="utf-8")
    output = tmp_path / "artifact"
    result = build_pr_summary(repo, task_id="fixture-task", instruction="synthetic repair",
                              exit_code=0, elapsed_ms=123, token_count=8, output_dir=output)
    assert result["status"] == "ready_for_review"
    assert result["changed_files"] == ["module.py"]
    assert "repaired" in result["ast_top_level_symbols"]
    saved_patch = (output / "changes.patch").read_text(encoding="utf-8")
    assert "return False" in saved_patch and "return True" in saved_patch
    assert result["patch_artifact"] == "changes.patch"
    assert "Full patch: `changes.patch`" in (output / "PR_SUMMARY.md").read_text(encoding="utf-8")
    receipt = json.loads((output / "pr-dry-run.json").read_text(encoding="utf-8"))
    assert receipt["external_writes"] == 0


def test_pr_artifact_ast_impact_reports_changed_and_removed_definitions_only(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c",
                    "user.email=test@example.invalid", "commit", "--allow-empty", "-m", "base"],
                   check=True, capture_output=True)
    module = repo / "module.py"
    module.write_text(
        "def changed():\n    return 1\n\n"
        "def untouched():\n    return 2\n\n"
        "def removed():\n    return 3\n",
        encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "module.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c",
                    "user.email=test@example.invalid", "commit", "-m", "base module"],
                   check=True, capture_output=True)

    module.write_text(
        "def changed():\n    return 10\n\n"
        "def untouched():\n    return 2\n",
        encoding="utf-8")
    result = build_pr_summary(repo, task_id="ast-impact", instruction="synthetic",
                              exit_code=0, output_dir=tmp_path / "artifact")

    assert result["ast_impact"] == ["module.py:changed", "module.py:removed"]
    markdown = (tmp_path / "artifact" / "PR_SUMMARY.md").read_text(encoding="utf-8")
    assert "AST impact (changed top-level definitions): module.py:changed, module.py:removed" in markdown
    assert "module.py:untouched" not in markdown


def test_pr_artifact_preserves_staged_and_untracked_changes(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c",
                    "user.email=test@example.invalid", "commit", "--allow-empty", "-m", "base"],
                   check=True, capture_output=True)
    staged = repo / "staged.py"
    staged.write_text("def staged():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "staged.py"], check=True, capture_output=True)
    untracked = repo / "new_module.py"
    untracked.write_text("def added():\n    return 2\n", encoding="utf-8")
    output = tmp_path / "artifact"

    result = build_pr_summary(repo, task_id="mixed-worktree", instruction="synthetic",
                              exit_code=0, output_dir=output)

    patch = (output / "changes.patch").read_text(encoding="utf-8")
    assert result["status"] == "ready_for_review"
    assert result["changed_files"] == ["staged.py", "new_module.py"]
    assert result["ast_impact"] == ["new_module.py:added", "staged.py:staged"]
    assert "def staged()" in patch and "def added()" in patch
    assert "Untracked files: new_module.py" in result["diff_summary"]
    assert "added" in result["ast_top_level_symbols"]


def test_pr_builder_calls_injected_mock_github_api_once(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "--allow-empty", "-m", "base"], check=True, capture_output=True)
    calls = []

    class RecordingMockClient(MockGitHubAPIClient):
        def create_pull_request(self, *, title, body):
            calls.append((title, body))
            return super().create_pull_request(title=title, body=body)

    output = tmp_path / "artifact"
    build_pr_summary(repo, task_id="mock-api-task", instruction="synthetic",
                     exit_code=1, github_client=RecordingMockClient(), output_dir=output)

    assert len(calls) == 1
    title, body = calls[0]
    assert title == "CodePilot task mock-api-task"
    assert "Root cause: not_recorded" in body
    assert "content omitted" in body
    receipt = json.loads((output / "pr-dry-run.json").read_text(encoding="utf-8"))
    assert receipt["provider"] == "mock_github"
    assert receipt["dry_run"] is True
    assert receipt["external_api_calls"] == receipt["external_writes"] == 0
    assert receipt["body_sha256"]


def test_pr_artifact_omits_untrusted_task_text(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "core.longpaths", "true"],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "--allow-empty", "-m", "base",
                    "-c", "user.name=Test", "-c", "user.email=test@example.invalid"],
                   check=False, capture_output=True)
    output = tmp_path / "artifact"
    task_text = "Investigate api_key=synthetic-secret-value and render ![](https://example.invalid/image)"
    build_pr_summary(repo, task_id="secret-task", instruction=task_text,
                     exit_code=0, output_dir=output)
    markdown = (output / "PR_SUMMARY.md").read_text(encoding="utf-8")
    assert "synthetic-secret-value" not in markdown
    assert "api_key" not in markdown
    assert "example.invalid" not in markdown
    assert task_text not in markdown
    assert "content omitted" in markdown


def test_pr_summary_not_ready_when_agent_cli_fails_after_tests_pass(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "--allow-empty", "-m", "base"], check=True, capture_output=True)
    changed = repo / "change.py"
    changed.write_text("def changed():\n    return True\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "change.py"], check=True, capture_output=True)
    output = tmp_path / "artifact"

    result = build_pr_summary(repo, task_id="failed-cli", instruction="synthetic task",
                              exit_code=0, cli_exit_code=2, output_dir=output)

    assert result["test_exit_code"] == 0
    assert result["cli_exit_code"] == 2
    assert result["status"] == "not_ready"


def test_pr_summary_does_not_infer_test_success_from_cli_exit_code(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c",
                    "user.email=test@example.invalid", "commit", "--allow-empty", "-m", "base"],
                   check=True, capture_output=True)
    (repo / "change.py").write_text("value = 1\n", encoding="utf-8")

    result = build_pr_summary(repo, task_id="tests-not-run", instruction="synthetic",
                              exit_code=None, cli_exit_code=0, output_dir=tmp_path / "artifact")

    assert result["test_exit_code"] is None
    assert result["cli_exit_code"] == 0
    assert result["status"] == "not_ready"
    markdown = (tmp_path / "artifact" / "PR_SUMMARY.md").read_text(encoding="utf-8")
    assert "Docker test exit code: not recorded" in markdown


def test_pr_summary_root_cause_uses_only_structured_report_field(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "--allow-empty", "-m", "base"], check=True, capture_output=True)

    missing = build_pr_summary(repo, task_id="missing-root-cause", instruction="synthetic",
                               exit_code=1, output_dir=tmp_path / "missing")
    recorded = build_pr_summary(repo, task_id="recorded-root-cause", instruction="synthetic",
                                exit_code=1, run_report={"root_cause": "validated parser boundary"},
                                output_dir=tmp_path / "recorded")

    assert missing["root_cause"] == "not_recorded"
    assert "Root cause: not_recorded" in (tmp_path / "missing" / "PR_SUMMARY.md").read_text(encoding="utf-8")
    assert recorded["root_cause"] == "validated parser boundary"
    assert "Root cause: validated parser boundary" in (
        tmp_path / "recorded" / "PR_SUMMARY.md").read_text(encoding="utf-8")


def test_pr_summary_labels_agent_diagnosis_as_unverified_and_single_line(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c",
                    "user.email=test@example.invalid", "commit", "--allow-empty", "-m", "base"],
                   check=True, capture_output=True)

    result = build_pr_summary(
        repo,
        task_id="reported-diagnosis",
        instruction="synthetic",
        exit_code=1,
        run_report={"agent_diagnosis": "Parser rejects empty input.\n## injected heading"},
        output_dir=tmp_path / "artifact",
    )

    assert result["root_cause"] == "not_recorded"
    assert result["agent_diagnosis"] == "Parser rejects empty input. ## injected heading"
    markdown = (tmp_path / "artifact" / "PR_SUMMARY.md").read_text(encoding="utf-8")
    assert "Root cause: not_recorded" in markdown
    assert "Agent diagnosis (unverified): Parser rejects empty input. ## injected heading" in markdown


def test_parallel_tasks_get_separate_git_worktrees():
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1], prefix=".cp-worktree-test-") as root:
        tmp_path = Path(root)
        repo = tmp_path / "source"
        repo.mkdir()
        subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
        (repo / "file.txt").write_text("committed\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "file.txt"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "-m", "base"], check=True, capture_output=True)
        manager = GitWorktreeManager(repo, tmp_path / "worktrees")
        ids = ["a" * 32, "b" * 32]
        with ThreadPoolExecutor(max_workers=2) as pool:
            paths = list(pool.map(manager.create, ids))
        assert paths[0] != paths[1]
        (paths[0] / "file.txt").write_text("task one\n", encoding="utf-8")
        assert (paths[1] / "file.txt").read_text(encoding="utf-8") == "committed\n"
        assert (repo / "file.txt").read_text(encoding="utf-8") == "committed\n"
        for task_id in ids:
            manager.remove(task_id)


def test_parallel_mock_runners_have_unique_worktrees_and_container_ids():
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1],
                                     prefix=".cp-parallel-runner-") as root:
        tmp_path = Path(root)
        repo = tmp_path / "source"
        repo.mkdir()
        subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
        (repo / "base.txt").write_text("base\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "base.txt"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "-m", "base"], check=True, capture_output=True)
        manager = GitWorktreeManager(repo, tmp_path / "worktrees")
        barrier = threading.Barrier(2)
        observed = []
        observed_lock = threading.Lock()

        def mock_runner(task):
            worktree = manager.create(task["task_id"])
            container_name = "codepilot-" + uuid.uuid4().hex[:12]
            try:
                (worktree / f"{task['task_id']}.txt").write_text(task["instruction"], encoding="utf-8")
                barrier.wait(timeout=3)
                with observed_lock:
                    observed.append((task["task_id"], worktree, container_name))
                if task["instruction"] == "fail after worktree":
                    raise RuntimeError("synthetic runner failure")
                return {"container_name": container_name}
            finally:
                manager.remove(task["task_id"])

        store = TaskStore(tmp_path / "tasks.sqlite")
        tasks = [store.enqueue(delivery_id=f"d-{index}", event="issues", repository="org/repo",
                                instruction="fail after worktree" if index == 0 else f"task {index}")[0]
                 for index in range(2)]
        worker = TaskWorker(store, mock_runner, workers=2)
        try:
            assert worker.run_once() and worker.run_once()
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline and any(store.get(task["task_id"])["status"] == "running"
                                                      for task in tasks):
                time.sleep(.01)
        finally:
            worker.close()

        assert len(observed) == 2
        assert len({item[0] for item in observed}) == 2
        assert len({item[1] for item in observed}) == 2
        assert len({item[2] for item in observed}) == 2
        assert all(not item[1].exists() for item in observed)
        assert sorted(store.get(task["task_id"])["status"] for task in tasks) == ["failed", "succeeded"]


def test_worker_rejects_capacity_above_limit(tmp_path):
    import pytest

    with pytest.raises(ValueError, match="worker limits"):
        TaskWorker(TaskStore(tmp_path / "tasks.sqlite"), lambda _task: {}, workers=9)


def test_worker_capacity_keeps_excess_task_queued_until_slot_frees(tmp_path):
    store = TaskStore(tmp_path / "capacity.sqlite")
    tasks = [store.enqueue(delivery_id=f"capacity-{index}", event="issues", repository="org/repo",
                           instruction=f"synthetic capacity task {index}")[0]
             for index in range(3)]
    entered = threading.Barrier(3)
    release = threading.Event()

    def handler(task):
        entered.wait(timeout=2)
        release.wait(timeout=2)
        return {"completed_task": task["task_id"]}

    worker = TaskWorker(store, handler, workers=2)
    try:
        assert worker.run_once()
        assert worker.run_once()
        entered.wait(timeout=2)
        assert not worker.run_once()
        states = [store.get(task["task_id"])["status"] for task in tasks]
        assert states.count("running") == 2
        assert states.count("queued") == 1
    finally:
        release.set()
        worker.close()


def test_runner_always_attempts_worktree_cleanup_when_creation_fails(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    removed = []

    class FailingWorktreeManager:
        def __init__(self, _source, _root):
            pass

        def create(self, _task_id):
            raise RuntimeError("synthetic partial worktree creation failure")

        def remove(self, task_id):
            removed.append(task_id)

    monkeypatch.setattr("codepilot.webhook_runner.GitWorktreeManager", FailingWorktreeManager)
    runner = GitHubTaskRunner({"org/repo": source}, test_commands={"org/repo": "pytest -q"},
                              workspace_root=tmp_path / "worktrees", reports_root=tmp_path / "reports")
    task_id = "a" * 32

    import pytest
    with pytest.raises(RuntimeError, match="partial worktree"):
        runner({"repository": "org/repo", "task_id": task_id, "instruction": "synthetic task"})

    assert removed == [task_id]
