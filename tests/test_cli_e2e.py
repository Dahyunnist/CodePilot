import os
import json
import hashlib
import shutil
import subprocess
import re
from collections.abc import Sequence
from pathlib import Path

from codepilot.cli import build_parser, main
from codepilot.schemas import ChatMessage, ModelReply, ToolCall, ToolSpec
from codepilot.workspace import Workspace


class RepairScriptModel:
    """Deterministic model substitute for the full repair workflow."""

    def __init__(self) -> None:
        self.requests: list[list[ChatMessage]] = []
        self.tool_definitions: list[tuple[ToolSpec, ...]] = []
        self.replies = [
            ModelReply(
                tool_calls=[
                    ToolCall(
                        id="call-search",
                        name="search_code",
                        arguments={"query": "def parse_config", "path": "."},
                    )
                ]
            ),
            ModelReply(
                tool_calls=[
                    ToolCall(
                        id="call-read",
                        name="read_file",
                        arguments={"path": "config_parser.py", "reason": "Inspect the search match for the failing parser behavior."},
                    )
                ]
            ),
            ModelReply(
                tool_calls=[
                    ToolCall(id="call-test-fail", name="run_tests", arguments={})
                ]
            ),
            ModelReply(
                tool_calls=[
                    ToolCall(
                        id="call-patch",
                        name="apply_patch",
                        arguments={
                            "path": "config_parser.py",
                            "old_text": "if not line and text:\n            continue",
                            "new_text": "if not line:\n            continue",
                        },
                    )
                ]
            ),
            ModelReply(
                tool_calls=[
                    ToolCall(id="call-test-pass", name="run_tests", arguments={})
                ]
            ),
            ModelReply(
                tool_calls=[
                    ToolCall(id="call-diff", name="git_diff", arguments={})
                ]
            ),
            ModelReply(text="\u5df2\u4fee\u590d\u7a7a\u8f93\u5165\u5904\u7406\uff0c\u5e76\u901a\u8fc7\u5168\u90e8\u6d4b\u8bd5\u3002"),
        ]

    def complete(
        self,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        *,
        max_completion_tokens: int | None = None,
    ) -> ModelReply:
        assert tools
        self.requests.append(list(messages))
        self.tool_definitions.append(tuple(tools))
        return self.replies.pop(0)


class ApiContractScriptModel:
    """Offline CLI model script with one deliberate Skill-policy violation."""

    def __init__(self) -> None:
        self.requests: list[list[ChatMessage]] = []
        self.tool_definitions: list[tuple[ToolSpec, ...]] = []
        self.replies = [
            ModelReply(tool_calls=[ToolCall(id="forbidden-suggest", name="suggest_tests", arguments={})]),
            ModelReply(tool_calls=[ToolCall(id="api-search", name="search_code", arguments={"query": "nextCursor", "path": "."})]),
            ModelReply(tool_calls=[ToolCall(id="api-read-service", name="read_file", arguments={"path": "service.py", "reason": "检查服务端分页游标和响应字段。"})]),
            ModelReply(tool_calls=[ToolCall(id="api-references", name="find_references", arguments={"symbol": "paginate"})]),
            ModelReply(tool_calls=[ToolCall(id="api-read-client", name="read_file", arguments={"path": "client.py", "reason": "核对调用方读取的分页响应字段。"})]),
            ModelReply(tool_calls=[ToolCall(
                id="api-patch-service", name="apply_patch", arguments={
                    "path": "service.py",
                    "old_text": "cursor = cursor or 1\n    next_cursor = cursor + page_size if cursor + page_size < len(items) else 0\n    return {\"items\": items[cursor:cursor + page_size], \"nextCursor\": next_cursor}",
                    "new_text": "cursor = 0 if cursor is None else cursor\n    next_cursor = cursor + page_size if cursor + page_size < len(items) else None\n    return {\"items\": items[cursor:cursor + page_size], \"next_cursor\": next_cursor}",
                }
            )]),
            ModelReply(tool_calls=[ToolCall(
                id="api-patch-client", name="apply_patch", arguments={
                    "path": "client.py",
                    "old_text": 'return payload["results"], payload.get("nextCursor")',
                    "new_text": 'return payload["items"], payload.get("next_cursor")',
                }
            )]),
            ModelReply(tool_calls=[ToolCall(id="api-selected-tests", name="run_selected_tests", arguments={"paths": ["tests/test_api.py"]})]),
            ModelReply(tool_calls=[ToolCall(id="api-full-tests", name="run_tests", arguments={})]),
            ModelReply(tool_calls=[ToolCall(id="api-diff", name="git_diff", arguments={})]),
            ModelReply(text="已统一服务端与调用方分页契约，游标 0 和末页 null 均通过测试。"),
        ]

    def complete(
        self,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        *,
        max_completion_tokens: int | None = None,
    ) -> ModelReply:
        assert tools
        self.requests.append(list(messages))
        self.tool_definitions.append(tuple(tools))
        return self.replies.pop(0)


def make_demo_repo(tmp_path: Path) -> Path:
    source = (
        Path(__file__).parents[1]
        / "evals"
        / "cases"
        / "parse-config"
        / "repo"
    )
    repo = tmp_path / "demo-repo"
    shutil.copytree(
        source,
        repo,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc"),
    )
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(
        ["git", "config", "user.email", "tests@example.invalid"],
        cwd=repo,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "CodePilot Tests"],
        cwd=repo,
        check=True,
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "bug baseline"], cwd=repo, check=True)
    return repo


def make_api_contract_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "api-contract-repo"
    fixture = (
        Path(__file__).parents[1]
        / "evals"
        / "skills"
        / "cases"
        / "cli-api-contract-check"
        / "repo"
    )
    shutil.copytree(fixture, repo)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "tests@example.invalid"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "CodePilot Tests"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "api contract baseline"], cwd=repo, check=True)
    return repo


def fixture_tree_sha256(root: Path) -> str:
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and not ({".git", "__pycache__", ".pytest_cache"} & set(path.parts)):
            relative = path.relative_to(root).as_posix()
            content = path.read_bytes().replace(b"\r\n", b"\n")
            files[relative] = hashlib.sha256(content).hexdigest()
    canonical = json.dumps(files, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_fixture_tree_sha256_ignores_windows_checkout_line_endings(tmp_path):
    root = tmp_path / "fixture"
    root.mkdir()
    fixture_file = root / "sample.py"
    fixture_file.write_bytes(b"first\nsecond\n")
    lf_digest = fixture_tree_sha256(root)

    fixture_file.write_bytes(b"first\r\nsecond\r\n")

    assert fixture_tree_sha256(root) == lf_digest


def test_cli_validates_model_config_before_creating_workspace(
    tmp_path, capsys, monkeypatch
) -> None:
    repo = make_demo_repo(tmp_path)
    workspace_root = tmp_path / "workspaces"
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    for name in (
        "LLM_MODEL",
        "LLM_API_KEY",
        "LLM_BASE_URL",
        "LLM_TIMEOUT_SECONDS",
        "LLM_MAX_COMPLETION_TOKENS",
    ):
        monkeypatch.delenv(name, raising=False)

    exit_code = main(
        [
            "run",
            "--repo",
            str(repo),
            "--task",
            "修复 parse_config 空输入问题。",
            "--test-command",
            "python -m pytest tests -q",
            "--workspace-root",
            str(workspace_root),
        ]
    )

    assert exit_code == 2
    assert "ModelConfig" in capsys.readouterr().err
    assert not workspace_root.exists()


def test_cli_repairs_demo_repository(tmp_path, capsys) -> None:
    repo = make_demo_repo(tmp_path)

    model = RepairScriptModel()
    state_db = tmp_path / "reports" / "run-state.sqlite"
    exit_code = main(
        [
            "run",
            "--repo",
            str(repo),
            "--task",
            "\u4fee\u590d parse_config \u5904\u7406\u7a7a\u8f93\u5165\u65f6\u5d29\u6e83\u7684\u95ee\u9898\u3002",
            "--test-command",
            "python -m pytest tests -q",
            "--max-steps",
            "8",
            "--execution",
            "host",
            "--approve-host-tests",
            "--workspace-root",
            str(tmp_path / "workspaces"),
            "--reports-root",
            str(tmp_path / "reports"),
        ],
        model_client=model,
    )

    assert "始终使用简体中文" in model.requests[0][0].content
    assert "请用简体中文" in model.requests[0][1].content
    assert model.requests[1][-1].content.startswith(
        "工具执行结果：在仓库文本中搜索指定字符串"
    )
    available_tools = {
        tool.function.name: tool.function for tool in model.tool_definitions[0]
    }
    assert "search_code" in available_tools
    assert "query" in available_tools["search_code"].parameters["properties"]
    assert "搜索" in available_tools["search_code"].description
    read_file_parameters = available_tools["read_file"].parameters
    assert "reason" in read_file_parameters["required"]
    assert "read_file" in available_tools
    output = capsys.readouterr().out
    assert exit_code == 0
    assert "\u72b6\u6001\uff1a\u6210\u529f" in output
    assert "\u6a21\u578b\u6b65\u9aa4\uff1a7" in output
    assert "\u6d4b\u8bd5\uff1a\u901a\u8fc7" in output
    assert "-        if not line and text:" in output
    assert "+        if not line:" in output
    workspace = next((tmp_path / "workspaces").iterdir())
    assert "if not line:\n" in (workspace / "config_parser.py").read_text(encoding="utf-8")
    assert "if not line and text:\n" in (repo / "config_parser.py").read_text(
        encoding="utf-8"
    )
    assert len(list((tmp_path / "reports" / "traces").glob("*.jsonl"))) == 1
    assert len(list((tmp_path / "reports" / "runs").glob("*.md"))) == 1


def test_cli_scripted_skills_match_frozen_manifest_and_failure_paths(
    tmp_path, capsys, monkeypatch
):
    from codepilot.skills import get_skill

    manifest_path = (
        Path(__file__).parents[1] / "evals" / "skills" / "cli-scripted-manifest.json"
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    canonical = json.dumps(
        {key: value for key, value in manifest.items() if key != "manifest_sha256"},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    assert hashlib.sha256(canonical.encode("utf-8")).hexdigest() == manifest["manifest_sha256"]
    assert manifest["evidence_kind"] == "scripted_oracle"
    assert manifest["remote_model_calls"] == manifest["container_runs"] == 0
    assert "WorkspaceManager.prepare is stubbed" in manifest["workspace_preparation"]
    assert manifest["paired_model_experiment"] is False
    assert manifest["real_model_metrics"] == {
        "sample_count": 0,
        "success_rate": None,
        "cost_usd": None,
        "skill_effect": None,
    }

    pytest_case, api_case = manifest["cases"]
    fixture_root = Path(__file__).parents[1]
    for case in manifest["cases"]:
        skill = get_skill(case["skill_id"])
        assert fixture_tree_sha256(
            fixture_root / case["repository_fixture"]
        ) == case["repository_tree_sha256"]
        assert case["input_contract"] == list(skill.input_contract)
        assert case["allowed_tools"] == sorted(skill.allowed_tools)
        assert case["exit_conditions"] == list(skill.exit_conditions)
        assert case["budget"] == {
            "max_steps": skill.max_steps,
            "max_test_attempts": skill.max_test_attempts,
            "max_total_tokens": skill.max_total_tokens,
        }

    def use_synthetic_repo_as_workspace(_manager, source, _run_id, *, require_clean_source=False):
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=source, capture_output=True,
            text=True, check=True,
        ).stdout.strip()
        return Workspace(source=source, path=source, base_commit=commit)

    monkeypatch.setattr(
        "codepilot.cli.WorkspaceManager.prepare", use_synthetic_repo_as_workspace
    )

    pytest_repo = make_demo_repo(tmp_path)
    pytest_model = RepairScriptModel()
    pytest_exit = main(
        [
            "run", "--repo", str(pytest_repo), "--task", pytest_case["instruction"],
            "--test-command", " ".join(pytest_case["test_command"]),
            "--skill", pytest_case["skill_id"],
            "--max-steps", str(pytest_case["budget"]["max_steps"]),
            "--max-test-attempts", str(pytest_case["budget"]["max_test_attempts"]),
            "--max-tokens", str(pytest_case["budget"]["max_total_tokens"]),
            "--execution", "host", "--approve-host-tests",
            "--workspace-root", str(tmp_path / "w1"),
            "--reports-root", str(tmp_path / "r1"),
        ],
        model_client=pytest_model,
    )
    pytest_capture = capsys.readouterr()
    pytest_output = pytest_capture.out
    assert pytest_exit == 0, pytest_output + pytest_capture.err
    pytest_tools = {
        spec.function.name for spec in pytest_model.tool_definitions[0]
    }
    pytest_messages = "\n".join(
        message.content or ""
        for request in pytest_model.requests
        for message in request
    )
    pytest_trace_path = next((tmp_path / "r1" / "traces").glob("*.jsonl"))
    pytest_events = [
        json.loads(line) for line in pytest_trace_path.read_text(encoding="utf-8").splitlines()
    ]
    pytest_runs = [
        event["ok"] for event in pytest_events
        if event.get("event") == "tool_finished" and event.get("tool") == "run_tests"
    ]
    assert "状态：成功" in pytest_output and "测试：通过" in pytest_output
    assert pytest_tools == set(pytest_case["allowed_tools"])
    assert "pytest 失败定位与修复" in pytest_messages
    assert pytest_runs == [False, True]
    assert not pytest_model.replies
    assert len(pytest_model.requests) == pytest_case["scripted_model_turns"]

    api_repo = make_api_contract_repo(tmp_path)
    api_model = ApiContractScriptModel()
    api_exit = main(
        [
            "run", "--repo", str(api_repo), "--task", api_case["instruction"],
            "--test-command", " ".join(api_case["test_command"]),
            "--skill", api_case["skill_id"],
            "--max-steps", str(api_case["budget"]["max_steps"]),
            "--max-test-attempts", str(api_case["budget"]["max_test_attempts"]),
            "--max-tokens", str(api_case["budget"]["max_total_tokens"]),
            "--execution", "host", "--approve-host-tests",
            "--workspace-root", str(tmp_path / "w2"),
            "--reports-root", str(tmp_path / "r2"),
        ],
        model_client=api_model,
    )
    api_output = capsys.readouterr().out
    api_tools = {spec.function.name for spec in api_model.tool_definitions[0]}
    api_messages = "\n".join(
        message.content or ""
        for request in api_model.requests
        for message in request
    )
    api_trace_path = next((tmp_path / "r2" / "traces").glob("*.jsonl"))
    api_events = [
        json.loads(line) for line in api_trace_path.read_text(encoding="utf-8").splitlines()
    ]
    rejected_suggestion = next(
        event for event in api_events
        if event.get("event") == "tool_finished" and event.get("tool") == "suggest_tests"
    )
    api_test_results = [
        (event["tool"], event["ok"])
        for event in api_events
        if event.get("event") == "tool_finished"
        and event.get("tool") in {"run_selected_tests", "run_tests"}
    ]
    assert api_exit == 0
    assert "状态：成功" in api_output and "测试：通过" in api_output
    assert api_tools == set(api_case["allowed_tools"])
    assert "API 契约检查与跨文件修复" in api_messages
    assert rejected_suggestion["ok"] is False
    assert rejected_suggestion["error_type"] == "policy"
    assert api_test_results == [("run_selected_tests", True), ("run_tests", True)]
    assert not api_model.replies
    assert len(api_model.requests) == api_case["scripted_model_turns"]
    assert (api_repo / "service.py").read_text(encoding="utf-8").count("next_cursor") == 3
    assert 'payload["items"], payload.get("next_cursor")' in (
        api_repo / "client.py"
    ).read_text(encoding="utf-8")


def test_cli_runs_agent_through_mcp_stdio_tools(tmp_path, capsys) -> None:
    repo = make_demo_repo(tmp_path)
    model = RepairScriptModel()

    exit_code = main(
        [
            "run", "--repo", str(repo),
            "--task", "修复 parse_config 的空输入问题。",
            "--test-command", "python -m pytest tests -q",
            "--execution", "host", "--approve-host-tests",
            "--tool-backend", "mcp",
            "--workspace-root", str(tmp_path / "workspaces"),
            "--reports-root", str(tmp_path / "reports"),
            "--state-db", str(tmp_path / "reports" / "run-state.sqlite"),
        ],
        model_client=model,
    )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "状态：成功" in output
    assert "测试：通过" in output
    assert "-        if not line and text:" in output
    assert "+        if not line:" in output
    assert "repo_search" not in {
        spec.function.name for spec in model.tool_definitions[0]
    }
    assert "search_code" in {
        spec.function.name for spec in model.tool_definitions[0]
    }


def test_cli_can_apply_successful_patch_to_external_repository(tmp_path, capsys) -> None:
    repo = make_demo_repo(tmp_path)

    model = RepairScriptModel()
    state_db = tmp_path / "reports" / "run-state.sqlite"
    exit_code = main(
        [
            "run",
            "--repo",
            str(repo),
            "--task",
            "修复 parse_config 的空输入问题。",
            "--test-command",
            "python -m pytest tests -q",
            "--max-steps",
            "8",
            "--execution",
            "host",
            "--approve-host-tests",
            "--workspace-root",
            str(tmp_path / "workspaces"),
            "--reports-root",
            str(tmp_path / "reports"),
            "--apply-to-repo",
            "--state-db",
            str(state_db),
        ],
        model_client=model,
    )

    assert exit_code == 3
    pending = capsys.readouterr().out
    match = re.search(r"运行 ID：([A-Za-z0-9_-]+)", pending)
    assert match
    run_id = match.group(1)
    assert "回写审批待处理" in pending
    assert "if not line and text:" in (repo / "config_parser.py").read_text(encoding="utf-8")

    exit_code = main(
        ["resume", "--run-id", run_id, "--approve", "--state-db", str(state_db), "--reports-root", str(tmp_path / "reports")]
    )
    assert exit_code == 0
    assert "回写状态：applied" in capsys.readouterr().out
    assert "if not line:\n" in (repo / "config_parser.py").read_text(encoding="utf-8")
    source_tests = subprocess.run(
        ["python", "-m", "pytest", "-p", "no:cacheprovider", "tests", "-q"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert source_tests.returncode == 0, source_tests.stdout + source_tests.stderr
    source_diff = subprocess.run(
        ["git", "diff", "--check"], cwd=repo, capture_output=True, text=True
    )
    assert source_diff.returncode == 0, source_diff.stderr
    changed = subprocess.run(
        ["git", "status", "--short"], cwd=repo, capture_output=True, text=True
    )
    assert changed.stdout.splitlines() == [" M config_parser.py"]

    trace_path = tmp_path / "reports" / "traces" / f"{run_id}.jsonl"
    events = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    assert {item["trace_id"] for item in events} == {run_id}
    assert {item["run_id"] for item in events} == {run_id}
    assert "writeback_approval_requested" in {item["event"] for item in events}
    assert "writeback_approval_decided" in {item["event"] for item in events}
    assert "writeback_started" in {item["event"] for item in events}
    assert any(
        item["event"] == "writeback_finished" and item.get("outcome") == "applied"
        for item in events
    )
    checkpoint_events = [item for item in events if item["event"] == "checkpoint_resume"]
    assert len(checkpoint_events) == 1
    assert checkpoint_events[0]["outcome"] == "resumed"
    tool_spans = {}
    for item in events:
        if item["event"] == "tool_started":
            tool_spans[item["call_id"]] = item["span_id"]
        if item["event"] == "tool_finished" and item.get("call_id"):
            assert tool_spans[item["call_id"]] == item["span_id"]

    duplicate = main(
        ["resume", "--run-id", run_id, "--approve", "--state-db", str(state_db)]
    )
    assert duplicate == 2
    assert "拒绝重复恢复" in capsys.readouterr().err


def test_cli_auto_applies_verified_patch_in_same_run_and_keeps_untracked_files(tmp_path, capsys) -> None:
    repo = make_demo_repo(tmp_path)
    untracked = repo / "reports" / "existing.txt"
    untracked.parent.mkdir()
    untracked.write_text("keep this local file\n", encoding="utf-8")

    exit_code = main(
        [
            "run", "--repo", str(repo),
            "--task", "修复 parse_config 的空输入问题。",
            "--test-command", "python -m pytest tests -q",
            "--execution", "host", "--approve-host-tests",
            "--workspace-root", str(tmp_path / "workspaces"),
            "--reports-root", str(tmp_path / "reports"),
            "--apply-to-repo", "--auto-approve-writeback",
        ],
        model_client=RepairScriptModel(),
    )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "回写状态：applied" in output
    assert "if not line:\n            continue" in (repo / "config_parser.py").read_text(encoding="utf-8")
    assert untracked.read_text(encoding="utf-8") == "keep this local file\n"


def test_auto_approve_writeback_requires_apply_flag(tmp_path, capsys) -> None:
    model = RepairScriptModel()
    exit_code = main(
        [
            "run", "--repo", str(tmp_path), "--task", "repair",
            "--test-command", "pytest", "--auto-approve-writeback",
        ],
        model_client=model,
    )

    assert exit_code == 2
    assert not model.requests
    assert "必须同时指定 --apply-to-repo" in capsys.readouterr().err


def test_cli_default_total_token_budget_is_64000() -> None:
    args = build_parser().parse_args(
        ["run", "--repo", ".", "--task", "repair", "--test-command", "pytest"]
    )

    assert args.max_tokens == 64_000


def test_cli_missing_checkpoint_does_not_emit_checkpoint_resume(tmp_path, capsys) -> None:
    run_id = "missing-checkpoint"
    reports = tmp_path / "reports"
    exit_code = main([
        "resume", "--run-id", run_id, "--reject",
        "--state-db", str(tmp_path / "empty-state.sqlite"),
        "--reports-root", str(reports),
    ])

    assert exit_code == 2
    assert "错误：" in capsys.readouterr().err
    trace_path = reports / "traces" / f"{run_id}.jsonl"
    events = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    assert "resume_requested" in {item["event"] for item in events}
    assert "checkpoint_resume" not in {item["event"] for item in events}


def test_cli_rejects_writeback_after_restart(tmp_path, capsys) -> None:
    repo = make_demo_repo(tmp_path)
    state_db = tmp_path / "reports" / "run-state.sqlite"
    exit_code = main(
        [
            "run", "--repo", str(repo), "--task", "修复 parse_config 空输入问题。",
            "--test-command", "python -m pytest tests -q", "--execution", "host",
            "--approve-host-tests", "--workspace-root", str(tmp_path / "workspaces"),
            "--reports-root", str(tmp_path / "reports"), "--apply-to-repo",
            "--state-db", str(state_db),
        ],
        model_client=RepairScriptModel(),
    )
    assert exit_code == 3
    match = re.search(r"运行 ID：([A-Za-z0-9_-]+)", capsys.readouterr().out)
    assert match

    rejected = main(
        ["resume", "--run-id", match.group(1), "--reject", "--state-db", str(state_db)]
    )
    assert rejected == 1
    assert "回写状态：rejected" in capsys.readouterr().out
    assert "if not line and text:\n" in (repo / "config_parser.py").read_text(encoding="utf-8")


def test_cli_invalidates_approval_if_patch_changes_while_paused(tmp_path, capsys) -> None:
    repo = make_demo_repo(tmp_path)
    state_db = tmp_path / "reports" / "run-state.sqlite"
    workspace_root = tmp_path / "workspaces"
    exit_code = main(
        [
            "run", "--repo", str(repo), "--task", "修复 parse_config 空输入问题。",
            "--test-command", "python -m pytest tests -q", "--execution", "host",
            "--approve-host-tests", "--workspace-root", str(workspace_root),
            "--reports-root", str(tmp_path / "reports"), "--apply-to-repo",
            "--state-db", str(state_db),
        ],
        model_client=RepairScriptModel(),
    )
    assert exit_code == 3
    match = re.search(r"运行 ID：([A-Za-z0-9_-]+)", capsys.readouterr().out)
    assert match
    (workspace_root / match.group(1) / "config_parser.py").write_text(
        "changed after approval pause\n", encoding="utf-8"
    )

    resumed = main(
        ["resume", "--run-id", match.group(1), "--approve", "--state-db", str(state_db)]
    )
    assert resumed == 1
    output = capsys.readouterr().out
    assert "回写状态：stale_patch" in output
    assert "旧测试和审批均作废" in output
    assert "if not line and text:\n" in (repo / "config_parser.py").read_text(encoding="utf-8")


def test_cli_refuses_to_apply_when_external_repository_is_dirty(tmp_path, capsys) -> None:
    repo = make_demo_repo(tmp_path)
    (repo / "config_parser.py").write_text("uncommitted = True\n", encoding="utf-8")
    model = RepairScriptModel()

    exit_code = main(
        [
            "run",
            "--repo",
            str(repo),
            "--task",
            "修复 parse_config 的空输入问题。",
            "--test-command",
            "python -m pytest tests -q",
            "--apply-to-repo",
            "--workspace-root",
            str(tmp_path / "workspaces"),
            "--reports-root",
            str(tmp_path / "reports"),
        ],
        model_client=model,
    )

    assert exit_code == 2
    assert not model.requests
    assert (repo / "config_parser.py").read_text(encoding="utf-8") == "uncommitted = True\n"
    assert "must be clean" in capsys.readouterr().err


def test_cli_revalidates_tests_after_writeback_approval_resume(tmp_path, capsys) -> None:
    repo = make_demo_repo(tmp_path)
    state_db = tmp_path / "reports" / "run-state.sqlite"
    counter = tmp_path / "test-runs.txt"
    test_file = tmp_path / "test_resume_revalidation.py"
    test_file.write_text(
        "from pathlib import Path\n"
        f"COUNTER = Path({str(counter)!r})\n"
        "def test_only_second_run_passes():\n"
        "    count = int(COUNTER.read_text() if COUNTER.exists() else '0')\n"
        "    COUNTER.write_text(str(count + 1))\n"
        "    assert count == 1\n",
        encoding="utf-8",
    )
    test_command = f"python -m pytest {test_file.as_posix()} -q"
    exit_code = main(
        [
            "run", "--repo", str(repo), "--task", "修复 parse_config 空输入问题。",
            "--test-command", test_command, "--execution", "host",
            "--approve-host-tests", "--workspace-root", str(tmp_path / "workspaces"),
            "--reports-root", str(tmp_path / "reports"), "--apply-to-repo",
            "--state-db", str(state_db),
        ],
        model_client=RepairScriptModel(),
    )
    assert exit_code == 3
    pending = capsys.readouterr().out
    match = re.search(r"运行 ID：([A-Za-z0-9_-]+)", pending)
    assert match

    resumed = main(
        [
            "resume", "--run-id", match.group(1), "--approve",
            "--state-db", str(state_db), "--reports-root", str(tmp_path / "reports"),
        ]
    )

    assert resumed == 1
    output = capsys.readouterr().out
    assert "恢复后的完整测试未通过" in output
    assert counter.read_text(encoding="utf-8") == "3"
    assert "if not line and text:\n" in (repo / "config_parser.py").read_text(encoding="utf-8")


def test_cli_rejects_writeback_when_review_diff_is_truncated(tmp_path, capsys) -> None:
    repo = make_demo_repo(tmp_path)
    model = RepairScriptModel()
    patch_call = model.replies[3].tool_calls[0]
    arguments = dict(patch_call.arguments)
    arguments["new_text"] += "\n        # " + ("review-limit-" * 2_000)
    model.replies[3] = ModelReply(
        tool_calls=[patch_call.model_copy(update={"arguments": arguments})]
    )

    exit_code = main(
        [
            "run", "--repo", str(repo), "--task", "修复 parse_config 空输入问题。",
            "--test-command", "python -m pytest tests -q", "--execution", "host",
            "--approve-host-tests", "--workspace-root", str(tmp_path / "workspaces"),
            "--reports-root", str(tmp_path / "reports"), "--apply-to-repo",
            "--state-db", str(tmp_path / "reports" / "run-state.sqlite"),
        ],
        model_client=model,
    )

    output = capsys.readouterr().out
    assert exit_code == 1
    assert "补丁完整差异无法被审批预览完整呈现" in output
    assert "回写审批待处理" not in output
    assert "if not line and text:\n" in (repo / "config_parser.py").read_text(encoding="utf-8")


def test_webhook_approval_real_graph_clean_source(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from codepilot.webhook import TaskStore
    from codepilot.webhook_runner import GitHubTaskRunner

    repo = make_demo_repo(tmp_path)
    store = TaskStore(tmp_path / "queue.db")
    store.enqueue(delivery_id="e2e", event="issues", repository="example/repo", instruction="修复解析")
    task = store.claim_next()
    key = task["task_id"]
    runner = GitHubTaskRunner({"example/repo": repo}, test_commands={"example/repo": "python -m pytest -q"},
                              workspace_root=tmp_path / "wt", reports_root=tmp_path / "reports")
    original = subprocess.run

    def local_cli(cmd, **kwargs):
        if isinstance(cmd, list) and cmd[1:3] == ["-m", "codepilot"]:
            argv = cmd[3:]
            assert argv[argv.index("--execution")+1] == "docker"
            # Outer offline container owns isolation. Only synthetic pytest fixtures run here.
            argv[argv.index("--execution")+1] = "host"
            return SimpleNamespace(returncode=main([*argv, "--approve-host-tests"],
                                                   model_client=RepairScriptModel()))
        return original(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", local_cli)
    store.finish(key, result=runner(task))
    assert store.get(key)["status"] == "needs_approval"
    assert (tmp_path / "wt" / key).is_dir()
    result = runner.decide(TaskStore(store.path), key, approved=True)
    assert result["status"] == "ready_for_review"
    assert store.get(key)["status"] == "succeeded"
    assert not (tmp_path / "wt" / key).exists()
    assert "if not line and text:" in (repo / "config_parser.py").read_text()
    patch = tmp_path / "reports" / "webhook-tasks" / key / "changes.patch"
    assert "+        if not line:" in patch.read_text()
