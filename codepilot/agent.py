"""Explicit Reason-Act-Observe loop for CodePilot Lite."""

from __future__ import annotations

import time
import uuid
import json
import math
import os
import hashlib
import threading
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence

from codepilot.model import ModelClientError
from codepilot.context_selector import ContextSelector
from codepilot.prompts import SYSTEM_PROMPT, task_prompt
from codepilot.security import redact_sensitive_text
from codepilot.skills import RepairSkill, get_skill
from codepilot.schemas import (
    AgentState,
    ChatMessage,
    ModelReply,
    RunResult,
    Task,
    ToolCall,
    ToolResult,
    ToolSpec,
)


class ModelLike(Protocol):
    def complete(
        self,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        *,
        max_completion_tokens: int | None = None,
    ) -> ModelReply: ...


class ToolRegistryLike(Protocol):
    def read_tools(self) -> Sequence[ToolSpec]: ...

    def execute(self, call: ToolCall) -> ToolResult: ...

    def execute_many(self, calls: Sequence[ToolCall]) -> list[ToolResult]: ...

    def can_execute_many_in_parallel(self, calls: Sequence[ToolCall]) -> bool: ...

    def requires_approval(self, call: ToolCall) -> bool: ...

    def approve(self, call: ToolCall) -> None: ...


class ApprovalProvider(Protocol):
    def approve(self, call: ToolCall) -> bool: ...


class TraceLike(Protocol):
    path: object

    def event(self, event: str, step: int, **fields: object) -> None: ...

    def tool_started(self, step: int, call: ToolCall) -> None: ...

    def tool_finished(
        self, step: int, result: ToolResult, call_id: str | None = None
    ) -> None: ...

    def patch_started(self, call: ToolCall) -> None: ...

    def patch_finished(self, call: ToolCall, result: ToolResult) -> None: ...


class Agent:
    """Ask the model, execute validated tools, and feed observations back."""

    def __init__(
        self,
        model: ModelLike,
        tools: ToolRegistryLike,
        *,
        approval: ApprovalProvider | None = None,
        tracer: TraceLike | None = None,
        run_id: str | None = None,
        context_selection_enabled: bool = True,
        max_model_retries: int = 0,
    ) -> None:
        if not 0 <= max_model_retries <= 2:
            raise ValueError("max_model_retries must be between 0 and 2")
        self.model = model
        self.tools = tools
        self.approval = approval
        self.tracer = tracer
        self.run_id = run_id or uuid.uuid4().hex
        self.context_selection_enabled = context_selection_enabled
        self.max_model_retries = max_model_retries

    _EXPLORATION_TOOLS = frozenset(
        {
            "read_project_instructions",
            "project_map",
            "search_symbols",
            "find_references",
            "list_files",
            "search_code",
            "read_file",
            "suggest_tests",
        }
    )
    _EXPLORATION_REMINDER_AFTER = 2
    _EXPLORATION_FOCUS_AFTER = 3
    _EXPLORATION_STOP_AFTER = 6
    _REPAIR_FOCUS_TOOLS = frozenset(
        {
            "read_file",
            "apply_patch",
            "suggest_tests",
            "run_selected_tests",
            "run_tests",
            "git_diff",
        }
    )

    def run(
        self,
        task: Task,
        *,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        resume_data: dict[str, Any] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> RunResult:
        """Run until the model finishes, errors, or exhausts max_steps."""
        started = time.perf_counter()
        skill = get_skill(task.skill_id)
        if skill:
            task = task.model_copy(
                update={
                    "max_steps": min(task.max_steps, skill.max_steps),
                    "max_test_attempts": min(task.max_test_attempts, skill.max_test_attempts),
                    "max_total_tokens": min(
                        task.max_total_tokens or skill.max_total_tokens,
                        skill.max_total_tokens,
                    ),
                }
            )
        elapsed_before_ms = int((resume_data or {}).get("elapsed_ms", 0))
        self._progress_callback = progress_callback
        self._progress_started = started
        self._progress_elapsed_before_ms = elapsed_before_ms
        if resume_data and resume_data.get("done"):
            if "agent_state" in resume_data:
                completed_state = AgentState.model_validate(resume_data["agent_state"])
                if completed_state.task.task_id != task.task_id:
                    raise ValueError("持久化任务与恢复任务 ID 不匹配")
                if completed_state.task != task:
                    raise ValueError(
                        "持久化任务配置与恢复任务不匹配；Skill、仓库、测试命令和预算必须保持一致"
                    )
            return RunResult.model_validate(resume_data["result"])
        if resume_data and "agent_state" in resume_data:
            state = AgentState.model_validate(resume_data["agent_state"])
            if state.task.task_id != task.task_id:
                raise ValueError("持久化任务与恢复任务 ID 不匹配")
            if state.task != task:
                raise ValueError(
                    "持久化任务配置与恢复任务不匹配；Skill、仓库、测试命令和预算必须保持一致"
                )
            if state.status in {"needs_approval", "needs_user_input"}:
                state.transition("running")
            tool_results = [
                ToolResult.model_validate(item)
                for item in resume_data.get("tool_results", [])
            ]
            raw_last_test = resume_data.get("last_test")
            last_test = ToolResult.model_validate(raw_last_test) if raw_last_test else None
            saved_workspace_hash = resume_data.get("workspace_state_sha256")
            if last_test is not None and not saved_workspace_hash:
                last_test = None
                self._trace(
                    "checkpoint_test_invalidated",
                    state.step_count,
                    reason="workspace_state_unknown",
                )
            elif (
                last_test is not None
                and saved_workspace_hash != _workspace_state_sha256(task.repo_path)
            ):
                last_test = None
                self._trace(
                    "checkpoint_test_invalidated",
                    state.step_count,
                    reason="workspace_state_changed",
                )
        else:
            state = AgentState(
                task=task,
                messages=[
                    ChatMessage(role="developer", content=SYSTEM_PROMPT),
                    ChatMessage(role="user", content=task_prompt(task)),
                ],
                workspace_path=task.repo_path,
            )
            tool_results = []
            last_test = None
        repository_files = _count_repository_files(task.repo_path)
        context_budget = _effective_context_budget(task, repository_files)
        max_observation_chars = _max_tool_observation_chars(context_budget)
        self._max_observation_chars = max_observation_chars
        self._trace(
            "task_context_profile",
            state.step_count,
            repository_files=repository_files,
            configured_context_chars=task.max_context_chars,
            effective_context_chars=context_budget,
            max_tool_observation_chars=max_observation_chars,
            max_total_tokens=task.max_total_tokens,
            skill_id=skill.skill_id if skill else None,
        )
        if state.pending_effect_id is not None:
            changed = (resume_data or {}).get("workspace_state_sha256") != _workspace_state_sha256(task.repo_path)
            state.transition("failed")
            return self._finish(state, tool_results, None, started,
                                error=f"工具执行中断，需人工核对，未重放。工作区变化={changed}",
                                failure_type="tool")
        if state.model_request_in_flight and state.pending_model_reply is None:
            state.transition("failed")
            return self._finish(
                state,
                tool_results,
                last_test,
                started,
                error=(
                    "上次模型请求中断，响应结果未知；为避免重复计费，未自动重发"
                ),
                failure_type="model",
            )
        self._save_progress(state, tool_results, last_test)
        self._trace("run_started", 0, task_id=task.task_id)

        from langgraph.graph import END, START, StateGraph

        def model_node(frame):
            nonlocal last_test
            if state.step_count >= task.max_steps and state.pending_model_reply is None:
                state.transition("max_steps")
                return self._finish(
                    state,
                    tool_results,
                    last_test,
                    started,
                    error=f"maximum step count reached: {task.max_steps}",
                    failure_type="budget",
                )

            if cancel_event is not None and cancel_event.is_set():
                state.transition("cancelled")
                self._trace("cancel", state.step_count, reason="requested", status="cancelled")
                return self._finish(
                    state,
                    tool_results,
                    last_test,
                    started,
                    error="run cancelled by caller",
                    failure_type="cancelled",
                )
            exploration_streak = state.attempts.get("__exploration_streak", 0)
            repair_focus = exploration_streak >= self._EXPLORATION_FOCUS_AFTER
            if (
                state.pending_model_reply is None
                and exploration_streak >= self._EXPLORATION_STOP_AFTER
            ):
                state.transition("needs_user_input")
                message = (
                    f"连续 {exploration_streak} 轮只读探索，没有代码修改。"
                    "Agent 已触发安全熔断并暂停；只有存在具体需求歧义时，才需用户补充信息。"
                )
                self._trace(
                    "exploration_circuit_breaker",
                    state.step_count,
                    consecutive_read_only_rounds=exploration_streak,
                )
                return self._finish(
                    state,
                    tool_results,
                    last_test,
                    started,
                    final_text=message,
                    error=message,
                    failure_type="policy",
                )
            if self._elapsed_seconds(started) + elapsed_before_ms / 1000 >= task.max_elapsed_seconds:
                state.transition("budget_exceeded")
                return self._finish(
                    state,
                    tool_results,
                    last_test,
                    started,
                    error="elapsed time budget exceeded",
                    failure_type="budget",
                )
            resuming_reply = state.pending_model_reply is not None
            compacted = 0 if resuming_reply else _fit_context(
                state.messages,
                context_budget,
                deduplicate=self.context_selection_enabled,
                prioritize_layers=self.context_selection_enabled,
            )
            if compacted:
                self._trace(
                    "context_compacted",
                    state.step_count,
                    tool_messages=compacted,
                    context_chars=_context_chars(state.messages),
                    budget_chars=context_budget,
                )
            if repair_focus and not state.attempts.get("__repair_focus_sent"):
                state.messages.append(
                    ChatMessage(
                        role="developer",
                        content=(
                            "修复聚焦：只读探索已达 3 轮。请基于现有证据提交最小补丁并运行测试；"
                            "若确有阻止安全修复的需求歧义，请提出具体问题和选项。"
                            "不得继续搜索或重复读取，也不得把未验证补丁称为完成。"
                        ),
                    )
                )
                state.attempts["__repair_focus_sent"] = 1
                self._trace(
                    "repair_focus_entered",
                    state.step_count,
                    consecutive_read_only_rounds=exploration_streak,
                )
            available_tools = self.tools.read_tools()
            if skill:
                available_tools = tuple(
                    tool
                    for tool in available_tools
                    if tool.function.name in skill.allowed_tools
                )
            if repair_focus:
                available_tools = tuple(
                    tool
                    for tool in available_tools
                    if tool.function.name in self._REPAIR_FOCUS_TOOLS
                    and not (
                        tool.function.name == "read_file"
                        and state.attempts.get("__repair_focus_read_count", 0) >= 1
                    )
                )
            if self.context_selection_enabled:
                available_tools = ContextSelector.order_tools(available_tools)
            self._trace(
                "context_selection_applied",
                state.step_count,
                strategy=(
                    ContextSelector.VERSION
                    if self.context_selection_enabled
                    else "baseline"
                ),
                layers=ContextSelector.describe_layers(available_tools),
                tool_count=len(available_tools),
            )
            if not resuming_reply and _context_chars(state.messages) > context_budget:
                state.transition("budget_exceeded")
                last_test = self._verify_patch_before_budget_stop(
                    state,
                    tool_results,
                    last_test,
                    available_tools,
                    skill,
                )
                return self._finish(
                    state,
                    tool_results,
                    last_test,
                    started,
                    error="conversation context budget exceeded",
                    failure_type="budget",
                )
            if resuming_reply:
                reply = state.pending_model_reply
                model_span_id = None
            else:
                remaining = (
                    task.max_total_tokens - state.tokens
                    if task.max_total_tokens is not None
                    else None
                )
                needs_test = last_test is None or not last_test.ok
                input_reserve = _estimate_request_tokens(state.messages, available_tools)
                configured_output = getattr(
                    getattr(self.model, "config", None), "max_completion_tokens", 1024
                )
                if task.skill_id == "synthetic-repair-eval":
                    configured_output = max(int(configured_output), 2_048)
                completion_ceiling = (
                    256
                    if last_test is not None and last_test.ok
                    else 2_048
                    if task.skill_id == "synthetic-repair-eval" or task.baseline_test_observation
                    else 512
                )
                output_limit = min(int(configured_output), completion_ceiling)
                if remaining is not None:
                    future_reserve = _protected_future_tokens(
                        context_budget,
                        available_tools,
                        needs_test=needs_test,
                    )
                    output_limit = min(
                        output_limit,
                        remaining - input_reserve - future_reserve,
                    )
                    minimum_output = min(int(configured_output), 128)
                    if output_limit < minimum_output:
                        state.transition("budget_exceeded")
                        last_test = self._verify_patch_before_budget_stop(
                            state,
                            tool_results,
                            last_test,
                            available_tools,
                            skill,
                        )
                        return self._finish(
                            state, tool_results, last_test, started,
                            error=(
                                "token budget cannot reserve current request and "
                                "required test/finalization calls"
                            ),
                            failure_type="budget",
                        )
                else:
                    future_reserve = 0
                state.step_count += 1
                model_span_id = uuid.uuid4().hex
                state.model_attempt_id = model_span_id
                state.model_request_in_flight = True
                self._save_progress(state, tool_results, last_test)
                self._trace(
                    "model_budget_reserved",
                    state.step_count,
                    estimated_input_tokens=input_reserve,
                    max_completion_tokens=output_limit,
                    remaining_tokens=remaining,
                    protected_future_tokens=future_reserve,
                    reserved_patch_tokens=_future_output_reservations()[0] if needs_test else 0,
                    reserved_test_tokens=_future_output_reservations()[1] if needs_test else 0,
                    reserved_final_tokens=_future_output_reservations()[2] if needs_test else 0,
                    needs_test=last_test is None or not last_test.ok,
                    effective_context_chars=context_budget,
                    hard_input_token_limit=getattr(
                        self.model, "max_input_tokens_per_request", None
                    ),
                    span_id=model_span_id,
                )
                failed_attempt_reserve = input_reserve + output_limit

                def request_node(attempt):
                    nonlocal remaining
                    retry_count = attempt["retries"]
                    if cancel_event is not None and cancel_event.is_set():
                        state.model_request_in_flight = False
                        state.transition("cancelled")
                        self._trace("cancel", state.step_count, reason="before_attempt")
                        return self._finish(state, tool_results, last_test, started,
                                            error="cancelled", failure_type="policy")
                    if retry_count:
                        state.model_attempt_id = uuid.uuid4().hex
                        self._save_progress(state, tool_results, last_test)
                        self._trace("model_attempt", state.step_count, span_id=state.model_attempt_id,
                                    attempt=retry_count + 1)
                    try:
                        reply = self.model.complete(
                            state.messages,
                            available_tools,
                            max_completion_tokens=output_limit,
                        )
                        return {'reply': reply}
                    except ModelClientError as exc:
                        diagnostic = exc.diagnostic or {}
                        malformed_tool_arguments = (
                            diagnostic.get("failure_reason_code")
                            == "malformed_tool_arguments"
                        )
                        retry_limit = max(
                            self.max_model_retries,
                            1 if malformed_tool_arguments else 0,
                        )
                        can_retry = exc.retryable and retry_count < retry_limit
                        if can_retry and remaining is not None:
                            required = (retry_count + 2) * failed_attempt_reserve + future_reserve
                            can_retry = remaining >= required
                        if can_retry:
                            retry_count += 1
                            if malformed_tool_arguments:
                                state.messages.append(
                                    ChatMessage(
                                        role="developer",
                                        content=(
                                            "上一次响应的工具参数不是有效 JSON，工具未执行。"
                                            "请重新生成合法 JSON 工具调用；字符串中的换行和反斜杠必须正确转义。"
                                            "不要重复无效参数，也不要改变任务范围。"
                                        ),
                                    )
                                )
                            if task.max_total_tokens is not None:
                                state.tokens += failed_attempt_reserve
                                remaining -= failed_attempt_reserve
                            self._trace(
                                "retry",
                                state.step_count,
                                attempt=retry_count,
                                max_retries=retry_limit,
                                reason=(
                                    "malformed_tool_arguments"
                                    if malformed_tool_arguments
                                    else "transient_model_error"
                                ),
                                span_id=model_span_id,
                            )
                            return {'retries': retry_count}
                        self._trace(
                            "model_failed",
                            state.step_count,
                            span_id=model_span_id,
                            error=str(exc),
                        )
                        state.model_request_in_flight = False
                        self._save_progress(state, tool_results, last_test)
                        state.transition("failed")
                        return self._finish(
                            state,
                            tool_results,
                            last_test,
                            started,
                            error=str(exc),
                            failure_type="model",
                            model_failure_diagnostic=exc.diagnostic,
                        )


                requests = StateGraph(object)
                requests.add_node("request", request_node)
                requests.add_edge(START, "request")
                requests.add_conditional_edges(
                    "request",
                    lambda result: "request" if isinstance(result, dict) and "retries" in result else END,
                    {"request": "request", END: END},
                )
                outcome = requests.compile().invoke(
                    {"retries": 0}, {"recursion_limit": max(4, self.max_model_retries + 3)}
                )
                if isinstance(outcome, RunResult):
                    return outcome
                reply = outcome["reply"]
                state.model_request_in_flight = False
                state.tokens += reply.input_tokens + reply.output_tokens
                if cancel_event is not None and cancel_event.is_set():
                    self._trace(
                        "cancel", state.step_count, reason="requested_during_model_call",
                        status="cancelled", span_id=model_span_id,
                    )
                    state.transition("cancelled")
                    return self._finish(
                        state,
                        tool_results,
                        last_test,
                        started,
                        error="run cancelled by caller",
                        failure_type="cancelled",
                    )
                if reply.tool_calls and all(
                    call.name in self._EXPLORATION_TOOLS for call in reply.tool_calls
                ):
                    state.attempts["__exploration_streak"] = exploration_streak + 1
                    if (
                        state.attempts["__exploration_streak"]
                        == self._EXPLORATION_REMINDER_AFTER
                    ):
                        self._trace(
                            "exploration_reminder",
                            state.step_count,
                            consecutive_read_only_rounds=state.attempts[
                                "__exploration_streak"
                            ],
                        )
                else:
                    state.attempts["__exploration_streak"] = 0
                state.pending_model_reply = reply
                state.pending_tool_index = 0
                state.messages.append(reply.to_assistant_message())
                self._save_progress(state, tool_results, last_test)

            self._trace(
                "model_finished",
                state.step_count,
                input_tokens=reply.input_tokens,
                cached_input_tokens=reply.cached_input_tokens,
                output_tokens=reply.output_tokens,
                input_token_upper_bound=getattr(
                    self.model, "last_input_token_upper_bound", None
                ),
                tool_calls=len(reply.tool_calls),
                span_id=model_span_id or uuid.uuid4().hex,
            )
            if task.max_total_tokens is not None and state.tokens > task.max_total_tokens:
                state.transition("budget_exceeded")
                return self._finish(
                    state,
                    tool_results,
                    last_test,
                    started,
                    error="token budget exceeded",
                    failure_type="budget",
                )
            if self._elapsed_seconds(started) + elapsed_before_ms / 1000 >= task.max_elapsed_seconds:
                state.transition("budget_exceeded")
                return self._finish(
                    state,
                    tool_results,
                    last_test,
                    started,
                    error="elapsed time budget exceeded",
                    failure_type="budget",
                )

            if not reply.tool_calls:
                state.pending_model_reply = None
                read_policy_blocked = any(
                    result.tool_name == "read_file"
                    and result.error_type == "policy"
                    for result in tool_results
                )
                recoverable_incomplete = last_test is None and (
                    read_policy_blocked or task.skill_id == "synthetic-repair-eval"
                    or bool(task.baseline_test_observation)
                )
                recoverable_failure = last_test is not None and not last_test.ok
                recovery_count = state.attempts.get("__completion_recovery_sent", 0)
                recovery_limit = 2 if task.skill_id == "synthetic-repair-eval" else 1
                if (
                    (recoverable_incomplete or recoverable_failure)
                    and recovery_count < recovery_limit
                ):
                    state.attempts["__completion_recovery_sent"] = recovery_count + 1
                    if recoverable_failure:
                        recovery_message = (
                            "完整测试仍失败。不要结束任务；依据失败输出修复相关源码，"
                            "保持测试不变，重新运行完整测试并检查差异。"
                        )
                    elif read_policy_blocked:
                        recovery_message = (
                            "读取工具曾因安全策略拒绝调用。不要结束任务或重复被拒绝的调用。"
                            "只用仓库相对路径，并为 read_file 提供简体中文读取理由；"
                            "若目标确属仓库外、敏感文件或内部目录，停止并报告阻塞。"
                            "否则继续最小修复，运行完整测试并检查差异。"
                        )
                    else:
                        recovery_message = (
                            "任务尚未完成：没有完整测试结果。不要结束任务；"
                            "基于现有证据完成最小修复，再运行完整测试并检查差异。"
                        )
                    state.messages.append(
                        ChatMessage(
                            role="developer",
                            content=recovery_message,
                        )
                    )
                    self._trace(
                        "completion_recovery_requested",
                        state.step_count,
                        reason=(
                            "failed_tests"
                            if recoverable_failure
                            else "read_policy"
                            if read_policy_blocked
                            else "incomplete_repair"
                        ),
                    )
                    return {"route": "model"}
                if last_test is None:
                    state.transition("failed")
                    error = "model finished before running the full test suite"
                    failure_type = "test"
                elif not last_test.ok:
                    state.transition("failed")
                    error = "model finished while tests were failing"
                    failure_type = "test"
                else:
                    state.transition("success")
                    error = None
                    failure_type = None
                return self._finish(
                    state,
                    tool_results,
                    last_test,
                    started,
                    final_text=reply.text or "",
                    error=error,
                    failure_type=failure_type,
                )

            return {"route": "tools", "reply": reply, "available": available_tools,
                    "focus": repair_focus, "resuming": resuming_reply}

        def tools_node(frame):
            nonlocal last_test
            reply = frame["reply"]
            available_tools = frame["available"]
            repair_focus = frame["focus"]
            resuming_reply = frame["resuming"]
            can_parallel = getattr(
                self.tools, "can_execute_many_in_parallel", lambda unused: False
            )
            execute_many = getattr(self.tools, "execute_many", None)
            if (
                not resuming_reply
                and execute_many is not None
                and not repair_focus
                and (skill is None or all(call.name in skill.allowed_tools for call in reply.tool_calls))
                and can_parallel(reply.tool_calls)
            ):
                for call in reply.tool_calls:
                    state.attempts[call.name] = state.attempts.get(call.name, 0) + 1
                    if self.tracer:
                        self.tracer.tool_started(state.step_count, call)
                results = execute_many(reply.tool_calls)
                for call, result in zip(reply.tool_calls, results, strict=True):
                    last_test = self._record_tool_result(
                        state, tool_results, last_test, call, result, available_tools
                    )
                    if result.error_type == "timeout":
                        state.transition("timeout")
                        return self._finish(
                            state,
                            tool_results,
                            last_test,
                            started,
                            error=f"{call.name} timed out",
                            failure_type="tool",
                        )
                state.pending_tool_index = len(reply.tool_calls)
                self._save_progress(state, tool_results, last_test)
            else:
                for call_index in range(state.pending_tool_index, len(reply.tool_calls)):
                    if cancel_event is not None and cancel_event.is_set():
                        self._trace(
                            "cancel", state.step_count, reason="requested_before_tool",
                            status="cancelled",
                        )
                        state.transition("cancelled")
                        return self._finish(
                            state,
                            tool_results,
                            last_test,
                            started,
                            error="run cancelled by caller",
                            failure_type="cancelled",
                        )
                    call = reply.tool_calls[call_index]
                    test_attempts = sum(
                        state.attempts.get(name, 0)
                        for name in ("run_tests", "run_selected_tests")
                    )
                    if call.name in {"run_tests", "run_selected_tests"} and test_attempts >= task.max_test_attempts:
                        state.transition("budget_exceeded")
                        return self._finish(
                            state,
                            tool_results,
                            last_test,
                            started,
                            error="maximum test attempts reached",
                            failure_type="budget",
                        )

                    requires_approval = (
                        (skill is None or call.name in skill.allowed_tools)
                        and getattr(
                            self.tools, "requires_approval", lambda unused: False
                        )(call)
                    )
                    if requires_approval:
                        if self.approval is None or not self.approval.approve(call):
                            state.transition("needs_approval")
                            return self._finish(
                                state,
                                tool_results,
                                last_test,
                                started,
                                error=f"approval required for {call.name}",
                                failure_type="policy",
                            )
                        getattr(self.tools, "approve", lambda unused: None)(call)

                    state.attempts[call.name] = state.attempts.get(call.name, 0) + 1
                    if self.tracer:
                        self.tracer.tool_started(state.step_count, call)
                    if (
                        repair_focus
                        and call.name == "read_file"
                        and state.attempts.get("__repair_focus_read_count", 0) >= 1
                    ):
                        result = ToolResult(
                            tool_name=call.name,
                            ok=False,
                            stderr="修复聚焦阶段已完成一次定向读取；请基于现有证据修复并运行测试。",
                            error_type="policy",
                        )
                    else:
                        if call.name in {"apply_patch", "run_tests", "run_selected_tests"}:
                            state.pending_effect_id = call.id
                            self._save_progress(state, tool_results, last_test)
                        result = self._execute_tool(call, skill, repair_focus=repair_focus)
                        state.pending_effect_id = None
                    if repair_focus and call.name == "read_file" and result.ok:
                        state.attempts["__repair_focus_read_count"] = (
                            state.attempts.get("__repair_focus_read_count", 0) + 1
                        )
                    last_test = self._record_tool_result(
                        state, tool_results, last_test, call, result, available_tools
                    )
                    if (
                        repair_focus
                        and task.skill_id == "synthetic-repair-eval"
                        and call.name == "read_file"
                        and not result.ok
                        and result.error_type == "policy"
                        and state.attempts.get("__repair_focus_read_policy_prompts", 0) < 2
                    ):
                        state.attempts["__repair_focus_read_policy_prompts"] = (
                            state.attempts.get("__repair_focus_read_policy_prompts", 0) + 1
                        )
                        state.attempts["__exploration_streak"] = self._EXPLORATION_FOCUS_AFTER
                        state.messages.append(
                            ChatMessage(
                                role="developer",
                                content=(
                                    "读取请求已被策略拒绝。不要再调用 read_file 或其他只读工具。"
                                    "现有失败输出和源码证据足以继续：立即提交最小源码补丁，"
                                    "运行指定完整测试，再检查差异。不得修改测试。"
                                ),
                            )
                        )
                        self._trace(
                            "repair_focus_read_blocked_continue",
                            state.step_count,
                            blocked_read_prompts=state.attempts[
                                "__repair_focus_read_policy_prompts"
                            ],
                        )
                    state.pending_tool_index = call_index + 1
                    self._save_progress(state, tool_results, last_test)
                    if result.error_type == "timeout":
                        state.transition("timeout")
                        return self._finish(
                            state,
                            tool_results,
                            last_test,
                            started,
                            error=f"{call.name} timed out",
                            failure_type="tool",
                        )
            if (
                state.attempts.get("__exploration_streak")
                == self._EXPLORATION_REMINDER_AFTER
                and not state.attempts.get("__exploration_reminder_sent")
            ):
                state.messages.append(
                    ChatMessage(
                        role="developer",
                        content=(
                            "探索提醒：你已连续两轮只读探索。请基于现有证据选择最小补丁并运行测试；"
                            "若行为要求仍有歧义，请向用户提出具体问题。不要继续重复读取，也不要猜测或强行修改。"
                        ),
                    )
                )
                state.attempts["__exploration_reminder_sent"] = 1
                self._trace(
                    "exploration_reminder_delivered",
                    state.step_count,
                    consecutive_read_only_rounds=state.attempts[
                        "__exploration_streak"
                    ],
                )
            state.pending_model_reply = None
            state.pending_tool_index = 0
            self._save_progress(state, tool_results, last_test)

            return {"route": "model"}

        def route(frame):
            return END if isinstance(frame, RunResult) else frame["route"]

        graph = StateGraph(object)
        graph.add_node("model", model_node)
        graph.add_node("tools", tools_node)
        graph.add_edge(START, "model")
        for node in ("model", "tools"):
            graph.add_conditional_edges(node, route, {"model": "model", "tools": "tools", END: END})
        return graph.compile().invoke({}, {"recursion_limit": 2 * task.max_steps + 6})

    def _record_tool_result(
        self,
        state: AgentState,
        tool_results: list[ToolResult],
        last_test: ToolResult | None,
        call: ToolCall,
        result: ToolResult,
        available_tools: Sequence[ToolSpec],
    ) -> ToolResult | None:
        result = result.model_copy(
            update={
                "stdout": redact_sensitive_text(result.stdout),
                "stderr": redact_sensitive_text(result.stderr),
            }
        )
        observation_limit = getattr(self, "_max_observation_chars", 4_000)
        result = _bounded_tool_result(result, observation_limit)
        if self.tracer:
            if result.error_type == "policy":
                self.tracer.event(
                    "unsafe_action_blocked",
                    state.step_count,
                    tool=call.name,
                    rejection_category="tool_policy",
                )
            elif result.error_type == "timeout":
                self.tracer.event(
                    "timeout",
                    state.step_count,
                    tool=call.name,
                    call_id=call.id,
                )
            self.tracer.tool_finished(state.step_count, result, call.id)
        state.last_tool_result = result
        tool_results.append(result)
        if call.name == "run_tests":
            last_test = result
        elif call.name == "run_selected_tests":
            # Targeted tests guide iteration but cannot satisfy final acceptance.
            last_test = None
        elif call.name == "apply_patch" and result.ok:
            # A passing test result becomes stale after source changes.
            last_test = None
        state.messages.append(
            ChatMessage(
                role="tool",
                tool_call_id=call.id,
                content=_tool_observation(call.name, result, available_tools),
            )
        )
        return last_test

    def _verify_patch_before_budget_stop(
        self,
        state: AgentState,
        tool_results: list[ToolResult],
        last_test: ToolResult | None,
        available_tools: Sequence[ToolSpec],
        skill: RepairSkill | None,
    ) -> ToolResult | None:
        """Use remaining non-model budget to test a patch without declaring success."""
        if last_test is not None and last_test.ok:
            return last_test
        if "run_tests" not in {tool.function.name for tool in available_tools}:
            self._trace(
                "budget_verification_skipped",
                state.step_count,
                reason="run_tests_unavailable",
            )
            return last_test
        attempts = sum(
            state.attempts.get(name, 0)
            for name in ("run_tests", "run_selected_tests")
        )
        if attempts >= state.task.max_test_attempts:
            self._trace(
                "budget_verification_skipped",
                state.step_count,
                reason="test_attempt_limit",
            )
            return last_test

        diff_call = ToolCall(
            id=f"budget-diff-{state.step_count}", name="git_diff", arguments={}
        )
        diff_result = self.tools.execute(diff_call)
        if not diff_result.ok or diff_result.stdout.strip() in {"", "(no output)"}:
            self._trace(
                "budget_verification_skipped", state.step_count, reason="no_patch"
            )
            return last_test

        test_call = ToolCall(
            id=f"budget-final-tests-{state.step_count}",
            name="run_tests",
            arguments={},
        )
        if getattr(self.tools, "requires_approval", lambda unused: False)(test_call):
            self._trace(
                "budget_verification_skipped",
                state.step_count,
                reason="approval_required",
            )
            return last_test
        self._trace(
            "budget_verification_started",
            state.step_count,
            test_attempt=attempts + 1,
        )
        state.attempts["run_tests"] = state.attempts.get("run_tests", 0) + 1
        if self.tracer:
            self.tracer.tool_started(state.step_count, test_call)
        state.pending_effect_id = test_call.id
        self._save_progress(state, tool_results, last_test)
        result = self._execute_tool(test_call, skill, repair_focus=True)
        state.pending_effect_id = None
        last_test = self._record_tool_result(
            state, tool_results, last_test, test_call, result, available_tools
        )
        self._save_progress(state, tool_results, last_test)
        self._trace(
            "budget_verification_finished",
            state.step_count,
            ok=result.ok,
            terminal_status=state.status,
        )
        return last_test

    def _execute_tool(
        self,
        call: ToolCall,
        skill: RepairSkill | None,
        *,
        repair_focus: bool = False,
    ) -> ToolResult:
        if repair_focus and call.name not in self._REPAIR_FOCUS_TOOLS:
            return ToolResult(
                tool_name=call.name,
                ok=False,
                stderr=f"修复聚焦阶段禁止继续只读工具调用：{call.name}",
                error_type="policy",
            )
        if skill and call.name not in skill.allowed_tools:
            return ToolResult(
                tool_name=call.name,
                ok=False,
                stderr=f"工具不在当前 Skill 白名单中：{call.name}",
                error_type="policy",
            )
        if call.name != "apply_patch" or not self.tracer:
            return self.tools.execute(call)
        self.tracer.patch_started(call)
        try:
            result = self.tools.execute(call)
        except Exception:
            self.tracer.patch_finished(
                call, ToolResult(tool_name="apply_patch", ok=False, error_type="tool_error")
            )
            raise
        self.tracer.patch_finished(call, result)
        return result

    def _finish(
        self,
        state: AgentState,
        tool_results: list[ToolResult],
        last_test: ToolResult | None,
        started: float,
        *,
        final_text: str = "",
        error: str | None = None,
        failure_type: str | None = None,
        model_failure_diagnostic: dict | None = None,
    ) -> RunResult:
        diff_result = self.tools.execute(
            ToolCall(id="internal-git-diff", name="git_diff", arguments={})
        )
        diff = diff_result.stdout if diff_result.ok else ""
        if diff == "(no output)":
            diff = ""
        result = RunResult(
            status=state.status,
            run_id=self.run_id,
            final_text=final_text,
            diff=diff,
            test_result=last_test,
            tool_results=tool_results,
            steps=state.step_count,
            tokens=state.tokens,
            elapsed_ms=getattr(self, "_progress_elapsed_before_ms", 0)
            + max(0, round((time.perf_counter() - started) * 1000)),
            trace_file=getattr(self.tracer, "path", None),
            workspace_path=state.workspace_path,
            failure_type=failure_type,
            error=error,
            model_failure_diagnostic=model_failure_diagnostic,
        )
        self._save_progress(state, tool_results, last_test, result=result)
        if self.tracer and result.status == "budget_exceeded":
            self.tracer.event(
                "budget_exceeded",
                state.step_count,
                failure_type=result.failure_type,
                tokens=result.tokens,
                elapsed_ms=result.elapsed_ms,
            )
        self._trace(
            "run_finished",
            state.step_count,
            status=result.status,
            elapsed_ms=result.elapsed_ms,
            tokens=result.tokens,
            failure_type=result.failure_type,
        )
        return result

    def _trace(self, event: str, step: int, **fields: object) -> None:
        if self.tracer:
            self.tracer.event(event, step, **fields)

    @staticmethod
    def _elapsed_seconds(started: float) -> float:
        return time.perf_counter() - started

    def _save_progress(
        self,
        state: AgentState,
        tool_results: list[ToolResult],
        last_test: ToolResult | None,
        *,
        result: RunResult | None = None,
    ) -> None:
        callback = getattr(self, "_progress_callback", None)
        if callback is None:
            return
        started = getattr(self, "_progress_started", time.perf_counter())
        elapsed_before_ms = getattr(self, "_progress_elapsed_before_ms", 0)
        snapshot: dict[str, Any] = {
            "agent_state": state.model_dump(mode="json"),
            "tool_results": [item.model_dump(mode="json") for item in tool_results],
            "last_test": last_test.model_dump(mode="json") if last_test else None,
            "workspace_state_sha256": _workspace_state_sha256(state.task.repo_path),
            "elapsed_ms": elapsed_before_ms + max(0, round((time.perf_counter() - started) * 1000)),
            "done": result is not None,
        }
        if result is not None:
            snapshot["result"] = result.model_dump(mode="json")
        callback(snapshot)


def _context_chars(messages: list[ChatMessage]) -> int:
    return sum(len(json.dumps(message.to_api_dict(), ensure_ascii=False)) for message in messages)


def _workspace_state_sha256(root: Path) -> str:
    digest = hashlib.sha256()
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        for name in sorted(files):
            path = Path(current) / name
            relative = path.relative_to(root).as_posix()
            digest.update(relative.encode("utf-8"))
            digest.update(path.read_bytes())
    return digest.hexdigest()


def _estimate_request_tokens(
    messages: Sequence[ChatMessage], tools: Sequence[ToolSpec]
) -> int:
    """Reserve a byte-based upper bound before sending a request.

    UTF-8 byte volume is converted to a conservative token estimate; fixed
    framing allowance covers message and tool boundaries. Provider usage remains
    the final guard because tokenization varies by provider and model.
    """
    message_bytes = sum(
        len(json.dumps(message.to_api_dict(), ensure_ascii=False).encode("utf-8"))
        for message in messages
    )
    tool_bytes = len(
        json.dumps([tool.model_dump() for tool in tools], ensure_ascii=False).encode("utf-8")
    )
    payload_bytes = message_bytes + tool_bytes
    return math.ceil(payload_bytes / 3) + 16 * len(messages) + 64


def _count_repository_files(repo_root: Any, limit: int = 2_000) -> int:
    """Count repository files cheaply, stopping once scale is clear."""
    ignored = {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        "build",
        "dist",
    }
    count = 0
    for current, directories, files in os.walk(repo_root, followlinks=False):
        directories[:] = [name for name in directories if name.casefold() not in ignored]
        count += sum(1 for name in files if not (Path(current) / name).is_symlink())
        if count >= limit:
            return limit
    return count


def _effective_context_budget(task: Task, repository_files: int | None = None) -> int:
    """Scale conversation history by repository size, independently of token quota."""
    if repository_files is None:
        repository_files = _count_repository_files(task.repo_path)
    if task.skill_id == "synthetic-repair-eval":
        # Keep the complete tiny source/test files visible while limiting history.
        scale_limit = 14_000
    elif task.baseline_test_observation and repository_files >= 500:
        # A failing traceback and long tool turns must fit together. The
        # explicit user ceiling and remaining per-run tokens still apply.
        scale_limit = 24_000
    elif repository_files < 100:
        scale_limit = 16_000
    elif repository_files < 500:
        scale_limit = 12_000
    else:
        scale_limit = 12_000
    budget = min(task.max_context_chars, scale_limit)
    return budget


def _max_tool_observation_chars(context_budget: int) -> int:
    """Limit one tool result to a fraction of the task's context window."""
    return max(512, min(5_000, context_budget // 3))


def _protected_future_tokens(
    context_budget: int,
    tools: Sequence[ToolSpec],
    *,
    needs_test: bool,
) -> int:
    """Hold separately named output budget for patch, test, and final response."""
    if not needs_test:
        return 0
    return sum(_future_output_reservations())


def _future_output_reservations() -> tuple[int, int, int]:
    """Return patch, test-decision, and final-answer completion reserves."""
    return 512, 1_024, 512


def _bounded_tool_result(result: ToolResult, limit: int) -> ToolResult:
    """Keep useful edges of large tool output before adding it to history."""
    original_chars = len(result.stdout) + len(result.stderr)
    if original_chars <= limit:
        return result
    stderr_limit = min(len(result.stderr), max(128, limit // 3)) if result.stderr else 0
    stdout_limit = max(0, limit - stderr_limit)
    if not result.stdout and result.stderr:
        stderr_limit = limit
    return result.model_copy(
        update={
            "stdout": _bounded_tool_text(result.stdout, stdout_limit),
            "stderr": _bounded_tool_text(result.stderr, stderr_limit),
            "truncation_reason": "agent_context_observation_limit",
            "original_chars": original_chars,
            "retained_chars": min(limit, len(_bounded_tool_text(result.stdout, stdout_limit)) + len(_bounded_tool_text(result.stderr, stderr_limit))),
        }
    )


def _bounded_tool_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    marker = f"…已截断，原文共 {len(text)} 字符…"
    remaining = max(0, limit - len(marker))
    head = remaining // 2
    tail = remaining - head
    return f"{text[:head]}{marker}{text[-tail:] if tail else ''}"


def _tool_observation(
    tool_name: str, result: ToolResult, tools: Sequence[ToolSpec]
) -> str:
    description = next(
        (
            spec.function.description
            for spec in tools
            if spec.function.name == tool_name
        ),
        tool_name,
    )
    status = "成功" if result.ok else "失败"
    lines = [
        f"工具执行结果：{description}（{tool_name}）",
        f"执行状态：{status}",
    ]
    if result.evidence:
        label = "读取诊断：" if tool_name == "read_file" else "变更证据："
        lines.append(label + redact_sensitive_text(json.dumps(result.evidence, ensure_ascii=False)))
    if result.exit_code is not None:
        lines.append(f"退出码：{result.exit_code}")
    if result.error_type:
        lines.append(f"错误类型：{result.error_type}")
    if result.stdout:
        output = "（无输出）" if result.stdout == "(no output)" else result.stdout
        lines.extend(["标准输出：", output])
    if result.stderr:
        lines.extend(["错误输出：", result.stderr])
    return "\n".join(lines)


def _fit_context(
    messages: list[ChatMessage],
    budget: int,
    *,
    deduplicate: bool = True,
    prioritize_layers: bool = True,
) -> int:
    compacted = ContextSelector.deduplicate_history(messages) if deduplicate else 0
    while _context_chars(messages) > budget:
        pass_compacted = 0
        for message in messages:
            if _context_chars(messages) <= budget:
                break
            if message.role != "assistant" or not message.tool_calls:
                continue
            for call in message.tool_calls:
                if call.arguments:
                    call.arguments = {}
                    pass_compacted += 1
            compacted_content = "Historical tool-call details compacted."
            if message.content and message.content != compacted_content:
                message.content = compacted_content
                pass_compacted += 1
        tool_indexes = (
            ContextSelector.compaction_order(messages)
            if prioritize_layers
            else [
                index
                for index, message in enumerate(messages)
                if message.role == "tool" and message.content is not None
            ]
        )
        for index in tool_indexes:
            if _context_chars(messages) <= budget:
                break
            message = messages[index]
            message.content, did_compact = _compact_tool_observation(
                message.content or ""
            )
            if did_compact:
                pass_compacted += 1
        if _context_chars(messages) > budget:
            latest_developer = max(
                (index for index, message in enumerate(messages) if message.role == "developer"),
                default=-1,
            )
            for index, message in enumerate(messages):
                if _context_chars(messages) <= budget:
                    break
                if message.role == "assistant" and not message.tool_calls:
                    if message.reasoning_content is not None:
                        message.reasoning_content = None
                        pass_compacted += 1
                    if message.content and message.content != "Earlier assistant response compacted.":
                        message.content = "Earlier assistant response compacted."
                        pass_compacted += 1
                elif (
                    message.role == "developer"
                    and index != latest_developer
                    and message.content != "Earlier recovery guidance compacted."
                ):
                    message.content = "Earlier recovery guidance compacted."
                    pass_compacted += 1
        if not pass_compacted:
            break
        compacted += pass_compacted
    return compacted


def _compact_tool_observation(content: str) -> tuple[str, bool]:
    """Keep a bounded evidence excerpt when old tool output leaves context."""
    try:
        previous = json.loads(content)
    except json.JSONDecodeError:
        previous = None

    if isinstance(previous, dict) and previous.get("compacted") is True:
        original_chars = int(previous.get("original_chars", len(content)))
        summary = str(previous.get("summary", ""))
        excerpt_limit = 96
        if len(summary) <= excerpt_limit:
            return content, False
    else:
        original_chars = len(content)
        summary = content
        excerpt_limit = 320

    excerpt = _bounded_excerpt(summary, excerpt_limit)
    compacted = json.dumps(
        {
            "compacted": True,
            "original_chars": original_chars,
            "summary": excerpt,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    if compacted == content:
        return content, False
    return compacted, True


def _bounded_excerpt(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = limit // 2
    tail = limit - head
    omitted = len(text) - limit
    return f"{text[:head]}…省略 {omitted} 字符…{text[-tail:]}"

