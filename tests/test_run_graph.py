from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

from codepilot import run_graph
from codepilot import tracing
from codepilot.cli import _print_pending_approval
from codepilot.schemas import RunResult, Task, ToolCall, ToolResult
from codepilot.tracing import TraceLogger
from codepilot.workspace import Workspace, WorkspaceManager


def test_patch_review_matches_git_diff_across_line_endings():
    patch = b"diff --git a/file.txt b/file.txt\r\n+new line\r\n"
    reviewed = "diff --git a/file.txt b/file.txt\n+new line\n"

    assert run_graph._patch_matches_review(reviewed, patch)
    assert not run_graph._patch_matches_review(reviewed + "extra", patch)


class FakeOtelSpan:
    def __init__(self, name, context, attributes):
        self.name = name
        self.context = context
        self.attributes = dict(attributes or {})
        self.ended = False
        self.status = None

    def set_attribute(self, key, value):
        self.attributes[key] = value

    def set_status(self, status):
        self.status = status

    def end(self):
        self.ended = True


class FakeOtelTracer:
    def __init__(self):
        self.spans = []

    def start_span(self, name, *, context=None, attributes=None):
        span = FakeOtelSpan(name, context, attributes)
        self.spans.append(span)
        return span


def test_writeback_claim_is_atomic_across_concurrent_approvals(tmp_path):
    database = tmp_path / "state.sqlite"
    barrier = Barrier(2)

    def claim():
        barrier.wait(timeout=5)
        return run_graph._claim_writeback(database, "concurrent-run", "a" * 64)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _index: claim(), range(2)))

    assert sorted(outcomes) == [False, True]


def test_sqlite_checkpoint_resumes_approval_in_new_process(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    task_repo = tmp_path / "source"
    task_repo.mkdir()
    workspace_path = tmp_path / "workspace"
    workspace_path.mkdir()
    database = tmp_path / "state.sqlite"
    marker = tmp_path / "applied.txt"
    script = tmp_path / "durable_resume_child.py"
    script.write_text(
        """
import json
import sys
from pathlib import Path
from codepilot import run_graph
from codepilot.schemas import RunResult, Task, ToolResult
from codepilot.workspace import Workspace

mode, root_text = sys.argv[1:]
root = Path(root_text)
patch = "diff --git a/app.py b/app.py\\n"
run_id = "sqlite-restart-approval"
database = root / "state.sqlite"
source = root / "source"
workspace_path = root / "workspace"
marker = root / "applied.txt"
test_runs = root / "test-runs.txt"
run_graph._git_patch = lambda workspace, base: patch.encode()

class FakeManager:
    def apply_changes(self, workspace, *, expected_patch_sha256):
        marker.write_text(expected_patch_sha256, encoding="utf-8")
        return True

class FakeAgent:
    def run(self, task, *, progress_callback=None, resume_data=None):
        return RunResult(
            status="success", run_id=run_id, diff=patch,
            test_result=ToolResult(tool_name="run_tests", ok=True, exit_code=0),
        )

def agent_factory(task, current_run_id, runtime):
    return FakeAgent()

def execute_test(self, call):
    with test_runs.open("a", encoding="utf-8") as stream:
        stream.write("run\\n")
    return ToolResult(tool_name="run_tests", ok=True, exit_code=0)

run_graph.ToolRegistry.execute = execute_test
manager = FakeManager()
if mode == "start":
    task = Task(
        task_id=run_id, repo_path=source, instruction="synthetic repair",
        test_command=["python", "-m", "pytest"],
    )
    state = run_graph.start_durable_run(
        database=database, manager=manager, agent_factory=agent_factory,
        task=task,
        workspace=Workspace(source=source, path=workspace_path, base_commit="a" * 40),
        run_id=run_id, apply_to_repo=True,
        runtime={"execution_mode": "host", "host_tests_approved": True},
    )
    print(json.dumps({"pending": "__interrupt__" in state}))
else:
    state = run_graph.resume_durable_run(
        database=database, manager=manager, agent_factory=agent_factory,
        run_id=run_id, approved=True,
    )
    print(json.dumps({"delivery": state.get("delivery")}))
""".lstrip(),
        encoding="utf-8",
    )

    started = subprocess.run(
        [sys.executable, str(script), "start", str(tmp_path)],
        cwd=repo, env={**os.environ, "PYTHONPATH": str(repo)},
        capture_output=True, text=True,
    )
    assert started.returncode == 0, started.stderr
    assert json.loads(started.stdout)["pending"] is True
    assert not marker.exists()

    resumed = subprocess.run(
        [sys.executable, str(script), "resume", str(tmp_path)],
        cwd=repo, env={**os.environ, "PYTHONPATH": str(repo)},
        check=True, capture_output=True, text=True,
    )
    assert json.loads(resumed.stdout)["delivery"] == "applied"
    assert marker.read_text(encoding="utf-8")
    assert (tmp_path / "test-runs.txt").read_text(encoding="utf-8").splitlines() == ["run"]


def test_pending_approval_output_shows_expiration(tmp_path, capsys):
    state = {
        "__interrupt__": [
            SimpleNamespace(
                value={
                    "base_commit": "a" * 40,
                    "patch_sha256": "b" * 64,
                    "expires_at": "2030-01-01T00:30:00+00:00",
                    "source": "repository",
                }
            )
        ]
    }

    _print_pending_approval(state, "run-approval", tmp_path / "state.sqlite")

    assert "审批有效期至：2030-01-01T00:30:00+00:00" in capsys.readouterr().out


def test_expired_durable_approval_never_writes_back_and_keeps_trace_link(tmp_path, monkeypatch):
    run_id = "approval-expiry-offline"
    state_db = tmp_path / "reports" / "state.sqlite"
    trace_path = tmp_path / "reports" / "trace.jsonl"
    patch_text = "diff --git a/app.py b/app.py\n+"
    apply_calls = []

    request_trace = TraceLogger(trace_path, run_id, trace_id="trace-expiry")

    class SuccessfulAgent:
        def run(self, task, *, progress_callback=None, resume_data=None):
            request_trace.event("run_started", 0)
            for step, call in enumerate(
                (
                    ToolCall(
                        id="read-call",
                        name="read_file",
                        arguments={"path": "app.py", "reason": "Inspect code."},
                    ),
                    ToolCall(
                        id="patch-call",
                        name="apply_patch",
                        arguments={
                            "path": "app.py",
                            "old_text": "old",
                            "new_text": "SENSITIVE_PATCH_TEXT",
                        },
                    ),
                    ToolCall(id="test-call", name="run_tests", arguments={}),
                ),
                1,
            ):
                model_span = f"model-{step}"
                request_trace.event("model_budget_reserved", step, span_id=model_span)
                request_trace.event("model_finished", step, span_id=model_span)
                request_trace.tool_started(step, call)
                result = ToolResult(
                    tool_name=call.name,
                    ok=True,
                    stdout="SENSITIVE_TOOL_OUTPUT" if call.name == "read_file" else "",
                )
                if call.name == "apply_patch":
                    request_trace.patch_started(call)
                    request_trace.patch_finished(call, result)
                request_trace.tool_finished(step, result, call.id)
            request_trace.event("run_finished", 3, status="success")
            return RunResult(
                status="success",
                run_id=run_id,
                diff=patch_text,
                test_result=ToolResult(tool_name="run_tests", ok=True, exit_code=0),
            )

    class FakeWorkspaceManager:
        def apply_changes(self, workspace, *, expected_patch_sha256):
            apply_calls.append(workspace)
            return True

    def agent_factory(task, current_run_id, runtime):
        return SuccessfulAgent()

    monkeypatch.setattr(run_graph, "_git_patch", lambda workspace, base: patch_text.encode())
    task = Task(
        task_id=run_id,
        repo_path=tmp_path,
        instruction="Repair the test case.",
        test_command=["python", "-m", "pytest"],
    )
    workspace = Workspace(
        source=tmp_path / "source",
        path=tmp_path / "workspace",
        base_commit="a" * 40,
    )
    pending = run_graph.start_durable_run(
        database=state_db,
        manager=FakeWorkspaceManager(),
        agent_factory=agent_factory,
        task=task,
        workspace=workspace,
        run_id=run_id,
        apply_to_repo=True,
        runtime={"execution_mode": "host", "host_tests_approved": True},
        tracer=request_trace,
    )
    assert "__interrupt__" in pending
    window = run_graph._load_approval_window(state_db, run_id)
    assert window is not None

    expires_at = run_graph.datetime.fromisoformat(window["expires_at"])
    monkeypatch.setattr(
        run_graph,
        "_utc_now",
        lambda: expires_at + timedelta(seconds=1),
    )
    decision_trace = TraceLogger(trace_path, run_id, trace_id="trace-expiry")
    completed = run_graph.resume_durable_run(
        database=state_db,
        manager=FakeWorkspaceManager(),
        agent_factory=agent_factory,
        run_id=run_id,
        approved=True,
        tracer=decision_trace,
    )

    assert completed["delivery"] == "approval_expired"
    assert completed["result"]["status"] == "failed"
    assert "已过期" in completed["result"]["error"]
    assert apply_calls == []
    events = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    requested = [event for event in events if event["event"] == "writeback_approval_requested"]
    decided = [event for event in events if event["event"] == "writeback_approval_decided"]
    assert len(requested) == len(decided) == 1
    assert requested[0]["span_id"] == decided[0]["span_id"] == window["approval_span_id"]
    assert requested[0]["parent_span_id"] == decided[0]["parent_span_id"]
    assert {event["trace_id"] for event in events} == {"trace-expiry"}
    read_tool = next(event for event in events if event["event"] == "tool_started" and event["tool"] == "read_file")
    patch_tool = next(event for event in events if event["event"] == "tool_started" and event["tool"] == "apply_patch")
    patch_span = next(event for event in events if event["event"] == "patch_started")
    test_tool = next(event for event in events if event["event"] == "tool_started" and event["tool"] == "run_tests")
    prior_models = [event for event in events if event["event"] == "model_finished"]
    assert read_tool["parent_span_id"] == prior_models[0]["span_id"]
    assert patch_tool["parent_span_id"] == prior_models[1]["span_id"]
    assert patch_span["parent_span_id"] == patch_tool["span_id"]
    assert test_tool["parent_span_id"] == prior_models[2]["span_id"]
    assert requested[0]["parent_span_id"] == prior_models[2]["span_id"]
    serialized_trace = trace_path.read_text(encoding="utf-8")
    assert "SENSITIVE_PATCH_TEXT" not in serialized_trace
    assert "SENSITIVE_TOOL_OUTPUT" not in serialized_trace
    assert any(event["event"] == "approval_expired" for event in events)
    assert any(
        event["event"] == "writeback_finished"
        and event.get("outcome") == "approval_expired"
        for event in events
    )


def test_valid_approval_revalidates_then_applies_once(tmp_path, monkeypatch):
    run_id = "approval-once-offline"
    state_db = tmp_path / "state.sqlite"
    patch_text = "diff --git a/app.py b/app.py\n"
    applied = []

    class SuccessfulAgent:
        def run(self, task, *, progress_callback=None, resume_data=None):
            return RunResult(
                status="success",
                run_id=run_id,
                diff=patch_text,
                test_result=ToolResult(tool_name="run_tests", ok=True, exit_code=0),
            )

    class FakeWorkspaceManager:
        def apply_changes(self, workspace, *, expected_patch_sha256):
            applied.append((workspace, expected_patch_sha256))
            return True

    def agent_factory(task, current_run_id, runtime):
        return SuccessfulAgent()

    monkeypatch.setattr(run_graph, "_git_patch", lambda workspace, base: patch_text.encode())
    monkeypatch.setattr(
        run_graph.ToolRegistry,
        "execute",
        lambda self, call: ToolResult(tool_name="run_tests", ok=True, exit_code=0),
    )
    task = Task(
        task_id=run_id,
        repo_path=tmp_path,
        instruction="Repair the test case.",
        test_command=["python", "-m", "pytest"],
    )
    workspace = Workspace(
        source=tmp_path / "source",
        path=tmp_path / "workspace",
        base_commit="a" * 40,
    )
    workspace.path.mkdir()
    manager = FakeWorkspaceManager()
    monkeypatch.setattr(tracing.otel_trace, "set_span_in_context", lambda span: span)
    otel = FakeOtelTracer()
    trace = TraceLogger(tmp_path / "trace.jsonl", run_id, otel_tracer=otel)
    trace.event("run_started", 0)
    pending = run_graph.start_durable_run(
        database=state_db,
        manager=manager,
        agent_factory=agent_factory,
        task=task,
        workspace=workspace,
        run_id=run_id,
        apply_to_repo=True,
        runtime={"execution_mode": "host", "host_tests_approved": True},
        tracer=trace,
    )
    assert "__interrupt__" in pending
    approval_span = next(
        span for span in otel.spans if span.name == "codepilot.writeback.approval"
    )
    assert approval_span.ended
    assert approval_span.attributes["codepilot.outcome"] == "waiting"
    assert approval_span.attributes["codepilot.run_id"] == run_id
    assert approval_span.attributes["codepilot.trace_id"] == run_id
    pending_event = next(
        event for event in map(json.loads, (tmp_path / "trace.jsonl").read_text().splitlines())
        if event["event"] == "writeback_approval_pending"
    )
    assert pending_event["outcome"] == "waiting"
    assert pending_event["run_id"] == run_id
    assert pending_event["trace_id"] == run_id

    completed = run_graph.resume_durable_run(
        database=state_db,
        manager=manager,
        agent_factory=agent_factory,
        run_id=run_id,
        approved=True,
        tracer=trace,
    )

    assert completed["delivery"] == "applied"
    assert completed["result"]["status"] == "success"
    assert len(applied) == 1
    approval_window = run_graph._load_approval_window(state_db, run_id)
    assert approval_window is not None
    assert applied[0][1] == approval_window["patch_sha256"]
    assert not run_graph._claim_writeback(
        state_db, run_id, approval_window["patch_sha256"]
    )
    try:
        run_graph.resume_durable_run(
            database=state_db,
            manager=manager,
            agent_factory=agent_factory,
            run_id=run_id,
            approved=True,
            tracer=trace,
        )
    except ValueError as exc:
        assert "拒绝重复恢复" in str(exc)
    else:
        raise AssertionError("completed writeback checkpoint accepted duplicate approval")
    assert len(applied) == 1


def test_patch_changed_after_writeback_claim_is_rejected(tmp_path, monkeypatch):
    run_id = "approval-patch-toctou"
    state_db = tmp_path / "state.sqlite"
    source = tmp_path / "source"
    source.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=source, check=True)
    subprocess.run(["git", "config", "user.email", "tests@example.invalid"], cwd=source, check=True)
    subprocess.run(["git", "config", "user.name", "CodePilot Tests"], cwd=source, check=True)
    source_file = source / "app.py"
    source_file.write_text("value = 'base'\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=source, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "baseline"], cwd=source, check=True)
    base_commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=source, check=True, capture_output=True, text=True
    ).stdout.strip()

    workspace_path = tmp_path / "workspace"
    shutil.copytree(source, workspace_path)
    workspace_file = workspace_path / "app.py"
    workspace_file.write_text("value = 'approved'\n", encoding="utf-8")
    workspace = Workspace(source=source, path=workspace_path, base_commit=base_commit)
    approved_patch = run_graph._git_patch(workspace_path, base_commit).decode("utf-8")

    class SuccessfulAgent:
        def run(self, task, *, progress_callback=None, resume_data=None):
            return RunResult(
                status="success",
                run_id=run_id,
                diff=approved_patch,
                test_result=ToolResult(tool_name="run_tests", ok=True, exit_code=0),
            )

    def agent_factory(task, current_run_id, runtime):
        return SuccessfulAgent()

    monkeypatch.setattr(
        run_graph.ToolRegistry,
        "execute",
        lambda self, call: ToolResult(tool_name="run_tests", ok=True, exit_code=0),
    )
    real_claim = run_graph._claim_writeback

    def claim_then_change_patch(database, current_run_id, patch_sha256):
        claimed = real_claim(database, current_run_id, patch_sha256)
        workspace_file.write_text("value = 'unapproved'\n", encoding="utf-8")
        return claimed

    monkeypatch.setattr(run_graph, "_claim_writeback", claim_then_change_patch)
    task = Task(
        task_id=run_id,
        repo_path=source,
        instruction="Fix the value.",
        test_command=["python", "-m", "pytest"],
    )
    manager = WorkspaceManager(tmp_path / "managed")
    trace = TraceLogger(tmp_path / "trace.jsonl", run_id)
    pending = run_graph.start_durable_run(
        database=state_db,
        manager=manager,
        agent_factory=agent_factory,
        task=task,
        workspace=workspace,
        run_id=run_id,
        apply_to_repo=True,
        runtime={"execution_mode": "host", "host_tests_approved": True},
        tracer=trace,
    )
    assert "__interrupt__" in pending

    completed = run_graph.resume_durable_run(
        database=state_db,
        manager=manager,
        agent_factory=agent_factory,
        run_id=run_id,
        approved=True,
        tracer=trace,
    )

    assert completed["delivery"] == "rejected"
    assert source_file.read_text(encoding="utf-8") == "value = 'base'\n"
