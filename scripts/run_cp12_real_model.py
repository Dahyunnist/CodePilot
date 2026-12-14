"""Run the public synthetic CP12 fixtures with the configured live model.

This runner never reads private gold. It reports test outcomes, not gold
accuracy. Set CODEPILOT_DOTENV to the local .env path before running.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Sequence
from urllib.parse import urlsplit
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from codepilot.agent import Agent
from codepilot.config import ModelConfig
from codepilot.model import ModelClient, ModelClientError, _input_token_upper_bound
from codepilot.schemas import ChatMessage, ModelReply, Task
from codepilot.skills import get_skill
from codepilot.tools.registry import ToolRegistry
from codepilot.workspace import WorkspaceManager

DATASET = ROOT / "evals" / "synthetic_cp12"
MANIFEST = DATASET / "manifest.json"
CAP_CNY = 30.0
BUDGET_LEDGER = ROOT / "reports" / "cp12-budget-ledger.local.json"
MAX_TOKENS_PER_FIXTURE = 48_000
# Conservative CNY rates from current DeepSeek Flash list prices, converted at
# ¥7.5 per USD. Cached-input discounts are intentionally ignored.
INPUT_CNY_PER_TOKEN = 0.00000225
OUTPUT_CNY_PER_TOKEN = 0.000009
# A fixture's combined input + output is capped at 48,000 tokens. Reserve each
# token at the higher rate so the estimate remains conservative if prices move.
MAX_CNY_PER_TOKEN = max(INPUT_CNY_PER_TOKEN, OUTPUT_CNY_PER_TOKEN)
FIXTURE_RESERVE_CNY = MAX_TOKENS_PER_FIXTURE * MAX_CNY_PER_TOKEN
TOTAL_RESERVE_CNY = FIXTURE_RESERVE_CNY * 12
ALLOWED_MODELS = {"deepseek-flash", "deepseek-v4-flash", "deepseek-v4-flash-vision-exp"}


def reserve_for_fixture_count(fixture_count: int) -> float:
    if type(fixture_count) is not int or not 1 <= fixture_count <= 12:
        raise ValueError("CP12 selected fixture count must be between 1 and 12")
    return round(fixture_count * FIXTURE_RESERVE_CNY, 6)


def load_budget_ledger(path: Path = BUDGET_LEDGER, *,
                       required_reserve_cny: float = TOTAL_RESERVE_CNY) -> dict:
    """Validate sanitized historical spend and reserve only remaining cap."""
    ledger = json.loads(path.read_text(encoding="utf-8"))
    if ledger.get("schema_version") != 1 or ledger.get("currency") != "CNY":
        raise ValueError("CP12 budget ledger schema is invalid")
    if ledger.get("project_cap_cny") != CAP_CNY:
        raise ValueError("CP12 project cap differs from the reviewed ledger")
    sources = ledger.get("sources")
    if not isinstance(sources, list) or len(sources) != 2:
        raise ValueError("CP12 ledger must bind both historical spend sources")
    for source in sources:
        if not isinstance(source, dict) or not re.fullmatch(r"[0-9a-f]{64}",
                                                            str(source.get("sha256", ""))):
            raise ValueError("CP12 ledger source hash is invalid")
    try:
        historical = float(ledger["historical_spend_cny"])
        previous_run = float(ledger["previous_cp12_run_cny"])
        recorded_remaining = float(ledger["remaining_cap_cny"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("CP12 ledger amounts are invalid") from exc
    values = (historical, previous_run, recorded_remaining)
    if any(not math.isfinite(value) or value < 0 for value in values):
        raise ValueError("CP12 ledger amounts must be finite and nonnegative")
    completed_runs = ledger.get("completed_runs", [])
    if not isinstance(completed_runs, list):
        raise ValueError("CP12 ledger completed runs are invalid")
    completed_spend = 0.0
    for run in completed_runs:
        if not isinstance(run, dict) or not re.fullmatch(
                r"[0-9a-f]{64}", str(run.get("sha256", ""))):
            raise ValueError("CP12 completed run source hash is invalid")
        try:
            cost = float(run["cost_cny"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("CP12 completed run cost is invalid") from exc
        if not math.isfinite(cost) or cost < 0 or cost > TOTAL_RESERVE_CNY:
            raise ValueError("CP12 completed run cost is outside its reserved bound")
        completed_spend += cost
    pending = ledger.get("pending_run")
    pending_reserve = 0.0
    if pending is not None:
        if not isinstance(pending, dict) or not pending.get("run_id"):
            raise ValueError("CP12 pending run reservation is invalid")
        try:
            pending_reserve = float(pending["reserve_cny"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("CP12 pending run reserve is invalid") from exc
        if not math.isfinite(pending_reserve) or not 0 < pending_reserve <= TOTAL_RESERVE_CNY:
            raise ValueError("CP12 pending run reserve is invalid")
        raise ValueError("CP12 has an unsettled run reservation; refusing another run")
    prior_spend = historical + previous_run + completed_spend + pending_reserve
    remaining = CAP_CNY - prior_spend
    if not math.isclose(recorded_remaining, remaining, rel_tol=0, abs_tol=1e-8):
        raise ValueError("CP12 ledger remaining cap does not match its source amounts")
    if (not math.isfinite(required_reserve_cny) or required_reserve_cny <= 0 or
            required_reserve_cny > TOTAL_RESERVE_CNY or remaining < required_reserve_cny):
        raise ValueError("CP12 selected-run reserve exceeds remaining project cap")
    return {
        "historical_spend_cny": historical,
        "previous_cp12_run_cny": previous_run,
        "completed_runs_cny": completed_spend,
        "pending_reserve_cny": pending_reserve,
        "prior_spend_cny": prior_spend,
        "remaining_cap_cny": remaining,
    }


def _write_budget_ledger(path: Path, ledger: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


def reserve_budget_run(path: Path, run_id: str, output_name: str,
                       reserve_cny: float = TOTAL_RESERVE_CNY) -> None:
    budget = load_budget_ledger(path, required_reserve_cny=reserve_cny)
    ledger = json.loads(path.read_text(encoding="utf-8"))
    ledger["pending_run"] = {
        "run_id": run_id,
        "output": output_name,
        "reserve_cny": reserve_cny,
    }
    ledger["remaining_cap_cny"] = round(
        budget["remaining_cap_cny"] - reserve_cny, 8
    )
    _write_budget_ledger(path, ledger)


def settle_budget_run(path: Path, run_id: str, report_path: Path,
                      actual_cost_cny: float) -> None:
    ledger = json.loads(path.read_text(encoding="utf-8"))
    pending = ledger.get("pending_run")
    if not isinstance(pending, dict) or pending.get("run_id") != run_id:
        raise ValueError("CP12 pending reservation does not match completed run")
    cost = float(actual_cost_cny)
    if not math.isfinite(cost) or cost < 0 or cost > float(pending["reserve_cny"]):
        raise ValueError("CP12 actual run cost exceeds its reserved bound")
    completed = ledger.setdefault("completed_runs", [])
    completed.append({
        "run_id": run_id,
        "output": report_path.name,
        "cost_cny": round(cost, 8),
        "sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
    })
    ledger["pending_run"] = None
    ledger["remaining_cap_cny"] = round(
        float(ledger["project_cap_cny"])
        - float(ledger["historical_spend_cny"])
        - float(ledger["previous_cp12_run_cny"])
        - sum(float(item["cost_cny"]) for item in completed),
        8,
    )
    _write_budget_ledger(path, ledger)


def record_completed_run(path: Path, report_path: Path) -> None:
    """Account a completed report created before the atomic run reservation existed."""
    ledger = json.loads(path.read_text(encoding="utf-8"))
    if ledger.get("pending_run") is not None:
        raise ValueError("cannot reconcile a report while another CP12 run is pending")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if report.get("suite_id") != "cp12-synthetic-oracle-calibration-v1":
        raise ValueError("report is not a CP12 live synthetic run")
    completed = ledger.setdefault("completed_runs", [])
    if any(item.get("output") == report_path.name for item in completed):
        raise ValueError("CP12 report is already accounted in the local ledger")
    cost = float(report["estimated_cost_cny"])
    if not math.isfinite(cost) or cost < 0 or cost > TOTAL_RESERVE_CNY:
        raise ValueError("CP12 report cost exceeds the full-run reserve")
    completed.append({
        "run_id": report_path.stem,
        "output": report_path.name,
        "cost_cny": round(cost, 8),
        "sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
    })
    ledger["remaining_cap_cny"] = round(
        float(ledger["project_cap_cny"])
        - float(ledger["historical_spend_cny"])
        - float(ledger["previous_cp12_run_cny"])
        - sum(float(item["cost_cny"]) for item in completed),
        8,
    )
    _write_budget_ledger(path, ledger)


def _budget_diagnostics(task: Task, result, elapsed_ms: int) -> dict:
    """Return numeric budget fields only; never persist prompts or tool output."""
    skill = get_skill(task.skill_id)
    effective_tokens = task.max_total_tokens
    if skill and effective_tokens is not None:
        effective_tokens = min(effective_tokens, skill.max_total_tokens)
    test_attempts = sum(
        item.tool_name in {"run_tests", "run_selected_tests"}
        for item in result.tool_results
    )
    return {
        "caps": {
            "max_total_tokens_effective": effective_tokens,
            "max_elapsed_seconds": task.max_elapsed_seconds,
            "max_steps": task.max_steps,
            "max_test_attempts": task.max_test_attempts,
        },
        "observed": {
            "tokens": result.tokens,
            "elapsed_ms": elapsed_ms,
            "steps": result.steps,
            "test_attempts": test_attempts,
        },
    }


def _budget_reason_code(result) -> str | None:
    if result.status != "budget_exceeded":
        return None
    known = {
        "conversation context budget exceeded": "conversation_context_limit",
        "token budget cannot reserve current request and required test/finalization calls":
            "request_and_finalization_reserve",
        "token budget exceeded": "total_token_limit",
        "elapsed time budget exceeded": "elapsed_time_limit",
        "maximum test attempts reached": "test_attempt_limit",
    }
    return known.get(result.error, "budget_exceeded_unclassified")


def _failure_reason_code(result) -> str | None:
    if result.failure_type == "budget":
        return _budget_reason_code(result)
    if result.failure_type != "model":
        return result.failure_type
    safe_diagnostic = getattr(result, "model_failure_diagnostic", None)
    if isinstance(safe_diagnostic, dict):
        code = safe_diagnostic.get("failure_reason_code")
        if isinstance(code, str) and code:
            return code
        status = safe_diagnostic.get("http_status")
        error_class = safe_diagnostic.get("error_class")
        if status == 429:
            return "provider_rate_limited"
        if status in {408, 504} or (isinstance(error_class, str) and "Timeout" in error_class):
            return "provider_timeout"
        if isinstance(status, int) and status >= 500:
            return "provider_server_error"
        if error_class == "APIConnectionError":
            return "provider_connection_error"
        if isinstance(error_class, str) and error_class:
            return "provider_request_error"
    error = result.error or ""
    if error.startswith("上次模型请求中断，响应结果未知；为避免重复计费，未自动重发"):
        return "model_response_state_uncertain_no_retry"
    if "model returned" in error or "tool call" in error:
        return "invalid_model_response"
    match = re.search(r"model request failed \(([^,)]+)(?:, HTTP (\d+))?\)", error)
    if not match:
        return "model_request_error_unclassified"
    error_class, status_text = match.groups()
    if status_text == "429":
        return "provider_rate_limited"
    if status_text in {"408", "504"} or "Timeout" in error_class:
        return "provider_timeout"
    if status_text and status_text.startswith("5"):
        return "provider_server_error"
    if error_class == "APIConnectionError":
        return "provider_connection_error"
    return "provider_request_error"


def _model_failure_diagnostic(result) -> dict | None:
    """Expose only safe transport metadata; never persist provider error bodies."""
    if result.failure_type != "model":
        return None
    diagnostic = getattr(result, "model_failure_diagnostic", None)
    if isinstance(diagnostic, dict):
        error_class = diagnostic.get("error_class")
        status = diagnostic.get("http_status")
        retryable = diagnostic.get("retryable")
        return {"error_class": error_class if isinstance(error_class, str) else "Unclassified",
                "http_status": status if isinstance(status, int) and not isinstance(status, bool) else None,
                "retryable": retryable if isinstance(retryable, bool) else None,
                "failure_reason_code": _failure_reason_code(result)}
    error = result.error or ""
    match = re.search(r"model request failed \(([^,)]+)(?:, HTTP (\d+))?\)", error)
    if match:
        error_class, status_text = match.groups()
        return {"error_class": error_class, "http_status": int(status_text) if status_text else None,
                "retryable": None,
                "failure_reason_code": _failure_reason_code(result)}
    if error.startswith("上次模型请求中断，响应结果未知；为避免重复计费，未自动重发"):
        return {"error_class": "ResponseStateUncertain", "http_status": None, "retryable": False,
                "failure_reason_code": "model_response_state_uncertain_no_retry"}
    if error.startswith("model returned") or "tool call" in error:
        return {"error_class": "ModelResponseError", "http_status": None, "retryable": False,
                "failure_reason_code": "invalid_model_response"}
    return {"error_class": "Unclassified", "http_status": None, "retryable": None,
            "failure_reason_code": "model_request_error_unclassified"}


def _classify_run_status(rows: list[dict], provider_requests: int) -> str:
    if provider_requests == 0:
        return "failed_before_model_calls"
    if any(item["agent_status"] != "success" or
           not item["post_repair_tests_passed"] for item in rows):
        return "completed_with_failures"
    return "completed"


def export_budget_timeline(events) -> list[dict]:
    """Export budget numbers only; discard all other event fields."""
    reservations = {}
    actuals = {}
    previous_reserved_step = 0
    invalid_timeline = False
    for event in events:
        if not isinstance(event, dict):
            continue
        name = event.get("event")
        step = event.get("step")
        if type(step) is not int or step < 1:
            continue
        if name == "model_budget_reserved":
            input_tokens = event.get("estimated_input_tokens")
            completion_tokens = event.get("max_completion_tokens")
            remaining_tokens = event.get("remaining_tokens")
            values = (input_tokens, completion_tokens, remaining_tokens)
            if any(type(value) not in (int, float) or not math.isfinite(value) or value < 0
                   for value in values):
                continue
            if step <= previous_reserved_step or step in reservations:
                invalid_timeline = True
                continue
            previous_reserved_step = step
            reservations[step] = {
                "step": step,
                "estimated_input_tokens": input_tokens,
                "max_completion_tokens": completion_tokens,
                "remaining_tokens": remaining_tokens,
            }
        elif name == "model_finished":
            input_tokens = event.get("input_tokens")
            output_tokens = event.get("output_tokens")
            values = (input_tokens, output_tokens)
            if any(type(value) not in (int, float) or not math.isfinite(value) or value < 0
                   for value in values):
                continue
            actuals[step] = {"actual_input_tokens": input_tokens,
                             "actual_output_tokens": output_tokens}

    if invalid_timeline:
        return []
    rows = []
    for step in sorted(reservations):
        rows.append({**reservations[step], **actuals.get(step, {
            "actual_input_tokens": None, "actual_output_tokens": None,
        })})
    return rows


class BudgetEventCollector:
    """Keep structured events in memory; public reports use a strict allowlist."""

    path = None

    def __init__(self) -> None:
        self.events = []

    def event(self, event: str, step: int, **fields: object) -> None:
        self.events.append({"event": event, "step": step, **fields})

    def tool_started(self, step, call) -> None:
        return None

    def tool_finished(self, step, result, call_id=None) -> None:
        return None

    def patch_started(self, call) -> None:
        return None

    def patch_finished(self, call, result) -> None:
        return None


class BudgetedModel:
    """Enforce per-fixture token and whole-run CNY limits before each call."""

    def __init__(self, client: ModelClient, *, cap_cny: float = CAP_CNY) -> None:
        self.client = client
        self.config = client.config
        self.cap_cny = cap_cny
        self.total_cost_cny = 0.0
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.provider_requests = 0
        self.per_fixture_tokens: dict[str, int] = {}
        self.per_fixture_cost: dict[str, float] = {}
        self.per_fixture_provider_requests: dict[str, int] = {}
        self.max_input_bound_by_fixture: dict[str, int] = {}
        self.blocked_requests_by_reason: dict[str, int] = {}
        self.current_fixture = ""

    def select_fixture(self, fixture_id: str) -> None:
        self.current_fixture = fixture_id
        self.per_fixture_tokens.setdefault(fixture_id, 0)
        self.per_fixture_cost.setdefault(fixture_id, 0.0)
        self.per_fixture_provider_requests.setdefault(fixture_id, 0)
        self.max_input_bound_by_fixture.setdefault(fixture_id, 0)

    def _block(self, reason: str, message: str, *, diagnostic: dict | None = None) -> None:
        self.blocked_requests_by_reason[reason] = (
            self.blocked_requests_by_reason.get(reason, 0) + 1
        )
        raise ModelClientError(message, diagnostic={
            "error_class": "BudgetedModel", "http_status": None,
            "retryable": False, "failure_reason_code": reason,
            **(diagnostic or {}),
        })

    def complete(
        self,
        messages: Sequence[ChatMessage],
        tools=(),
        *,
        max_completion_tokens: int | None = None,
    ) -> ModelReply:
        output_limit = max_completion_tokens or self.config.max_completion_tokens
        request = {
            "messages": [message.to_api_dict() for message in messages],
            "tools": [tool.model_dump() for tool in tools],
        }
        input_bound = _input_token_upper_bound(request)
        self.max_input_bound_by_fixture[self.current_fixture] = max(
            self.max_input_bound_by_fixture[self.current_fixture], input_bound
        )
        request_reserve = input_bound * INPUT_CNY_PER_TOKEN + output_limit * OUTPUT_CNY_PER_TOKEN
        fixture_tokens = self.per_fixture_tokens[self.current_fixture]
        if fixture_tokens + input_bound + output_limit > MAX_TOKENS_PER_FIXTURE:
            self._block(
                "fixture_token_cap", "CP12 per-fixture token cap reached; request was not sent",
                diagnostic={"observed_fixture_tokens": fixture_tokens,
                            "request_input_upper_bound": input_bound,
                            "reserved_output_tokens": output_limit,
                            "fixture_token_cap": MAX_TOKENS_PER_FIXTURE},
            )
        if self.total_cost_cny + request_reserve > self.cap_cny:
            self._block("run_cost_cap", "CP12 CNY budget cap reached; request was not sent")
        self.provider_requests += 1
        self.per_fixture_provider_requests[self.current_fixture] += 1
        reply = self.client.complete(
            messages, tools, max_completion_tokens=max_completion_tokens
        )
        cost = reply.input_tokens * INPUT_CNY_PER_TOKEN + reply.output_tokens * OUTPUT_CNY_PER_TOKEN
        self.total_input_tokens += reply.input_tokens
        self.total_output_tokens += reply.output_tokens
        self.total_cost_cny += cost
        self.per_fixture_tokens[self.current_fixture] += reply.input_tokens + reply.output_tokens
        self.per_fixture_cost[self.current_fixture] += cost
        if self.total_cost_cny > self.cap_cny:
            raise ModelClientError("CP12 observed usage exceeded CNY cap")
        return reply


def check_provider_balance(config: ModelConfig,
                           confirmed_balance_cny: float | None = None,
                           *, required_balance_cny: float = TOTAL_RESERVE_CNY) -> float:
    """Check DeepSeek CNY reserve using API or an explicit user-confirmed balance."""
    if config.model.casefold() not in ALLOWED_MODELS:
        raise ValueError("live CP12 evaluation requires an approved Flash model id")
    if not config.base_url or (urlsplit(config.base_url).hostname or "").casefold() != "api.deepseek.com":
        raise ValueError("live CP12 evaluation requires the approved DeepSeek API host")
    if confirmed_balance_cny is not None:
        try:
            balance = float(confirmed_balance_cny)
        except (TypeError, ValueError) as exc:
            raise ValueError("confirmed DeepSeek CNY balance is invalid") from exc
        if not math.isfinite(balance) or balance < required_balance_cny:
            raise ValueError("confirmed DeepSeek balance cannot cover selected CP12 reserve")
        return balance
    request = urllib.request.Request(
        "https://api.deepseek.com/user/balance",
        headers={"Authorization": f"Bearer {config.api_key.get_secret_value()}",
                 "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.loads(response.read())
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        raise ValueError("DeepSeek live balance preflight failed; no model call sent") from exc
    if not isinstance(payload, dict) or payload.get("is_available") is not True:
        raise ValueError("DeepSeek account reports unavailable balance; no model call sent")
    balances = payload.get("balance_infos")
    if not isinstance(balances, list):
        raise ValueError("DeepSeek balance response has no currency rows; no model call sent")
    for row in balances:
        if isinstance(row, dict) and row.get("currency") == "CNY":
            try:
                balance = float(row["total_balance"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("DeepSeek CNY balance is invalid; no model call sent") from exc
            if balance < required_balance_cny:
                raise ValueError("DeepSeek balance cannot cover selected CP12 reserve; no model call sent")
            return balance
    raise ValueError("DeepSeek account has no CNY balance row; no model call sent")


def _safe_path(relative: object) -> Path:
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ValueError("invalid fixture path")
    if ".." in Path(relative).parts:
        raise ValueError("fixture path escapes dataset")
    target = (DATASET / relative).resolve(strict=True)
    if DATASET.resolve() not in target.parents:
        raise ValueError("fixture path escapes dataset")
    return target


def _hash(path: Path) -> str:
    # Frozen fixtures are text; normalize Windows checkout CRLF to Git's LF hash.
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _check_manifest() -> tuple[dict, str]:
    raw = MANIFEST.read_bytes()
    manifest = json.loads(raw)
    rows = manifest.get("fixtures")
    if manifest.get("synthetic_only") is not True or manifest.get("blind") is not False:
        raise ValueError("dataset must be marked synthetic and non-blind")
    if manifest.get("fixture_count") != 12 or not isinstance(rows, list) or len(rows) != 12:
        raise ValueError("CP12 manifest must contain exactly 12 fixtures")
    for row in rows:
        for path_key, hash_key in (("issue_path", "issue_sha256"),
                                   ("source_path", "source_sha256"),
                                   ("tests_path", "tests_sha256")):
            if _hash(_safe_path(row[path_key])) != row[hash_key]:
                raise ValueError("public fixture hash mismatch")
    return manifest, hashlib.sha256(raw).hexdigest()


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                   text=True, timeout=20, shell=False)


def _make_source(root: Path, row: dict) -> Path:
    fixture_id = row["fixture_id"]
    source_dir = _safe_path(row["source_path"]).parent
    issue = _safe_path(row["issue_path"])
    tests = _safe_path(row["tests_path"])
    repo = root / f"source-{fixture_id}"
    shutil.copytree(source_dir, repo)
    (repo / "tests").mkdir(exist_ok=True)
    shutil.copy2(tests, repo / "tests" / "test_issue.py")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "cp12@example.invalid")
    _git(repo, "config", "user.name", "CP12 synthetic")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "冻结合成题基线")
    return repo


def _baseline(repo: Path) -> int:
    env = os.environ.copy()
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
        cwd=repo, env=env, capture_output=True, text=True, timeout=45, shell=False,
    )
    return result.returncode


def run(output: Path, dotenv: Path, ledger_path: Path = BUDGET_LEDGER,
        confirmed_balance_cny: float | None = None,
        fixture_ids: set[str] | None = None) -> dict:
    if output.exists():
        raise FileExistsError("refusing to overwrite output report")
    # Validate the frozen manifest before selecting a bounded run scope.
    manifest, manifest_sha = _check_manifest()
    all_rows = manifest["fixtures"]
    allowed_ids = {row["fixture_id"] for row in all_rows}
    selected_ids = allowed_ids if fixture_ids is None else set(fixture_ids)
    if not selected_ids or not selected_ids <= allowed_ids:
        raise ValueError("selected CP12 fixture IDs must be a non-empty frozen subset")
    rows_to_run = [row for row in all_rows if row["fixture_id"] in selected_ids]
    run_reserve_cny = reserve_for_fixture_count(len(rows_to_run))
    budget = load_budget_ledger(ledger_path, required_reserve_cny=run_reserve_cny)
    config = ModelConfig.from_env(dotenv)
    if len(rows_to_run) == len(all_rows):
        balance_cny = check_provider_balance(config, confirmed_balance_cny)
    else:
        balance_cny = check_provider_balance(config, confirmed_balance_cny,
                                             required_balance_cny=run_reserve_cny)
    client = ModelClient(config, max_input_tokens_per_request=24_000)
    model = BudgetedModel(client, cap_cny=run_reserve_cny)
    rows = []
    (ROOT / ".tmp").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cp12-real-model-", dir=ROOT / ".tmp") as temp_name:
        run_root = Path(temp_name).resolve()
        prepared = []
        for row in rows_to_run:
            fixture_id = row["fixture_id"]
            source_repo = _make_source(run_root, row)
            baseline_code = _baseline(source_repo)
            if baseline_code == 0:
                raise ValueError("a frozen CP12 baseline unexpectedly passed; no model calls sent")
            workspace = WorkspaceManager(run_root / "workspaces").prepare(source_repo, fixture_id)
            command = [sys.executable, "-m", "pytest", "--rootdir", str(workspace.path),
                       "-q", "-p", "no:cacheprovider", "tests"]
            prepared.append((row, baseline_code, workspace, command))

        run_id = uuid.uuid4().hex
        reserve_budget_run(ledger_path, run_id, output.name, run_reserve_cny)
        for row, baseline_code, workspace, command in prepared:
            fixture_id = row["fixture_id"]
            model.select_fixture(fixture_id)
            issue = _safe_path(row["issue_path"]).read_text(encoding="utf-8")
            task = Task(
                repo_path=workspace.path,
                instruction=f"{issue}\n请修复此合成仓库，并运行测试。不得读取仓库外的文件。",
                test_command=command,
                skill_id="synthetic-repair-eval",
                max_steps=10,
                max_test_attempts=3,
                max_elapsed_seconds=180,
                max_total_tokens=MAX_TOKENS_PER_FIXTURE,
            )
            registry = ToolRegistry(workspace.path, command, test_timeout_seconds=45,
                                    execution_mode="host", host_tests_approved=True)
            trace = BudgetEventCollector()
            started = time.perf_counter()
            result = Agent(model, registry, run_id=fixture_id, tracer=trace).run(task)
            test_ok = bool(result.test_result and result.test_result.ok)
            tool_names = [item.tool_name for item in result.tool_results]
            suggest_ms = sum(item.duration_ms for item in result.tool_results
                             if item.tool_name == "suggest_tests")
            elapsed_ms = round((time.perf_counter() - started) * 1000)
            budget_timeline = export_budget_timeline(trace.events)
            rows.append({
                "fixture_id": fixture_id,
                "category": row["category"],
                "public_input_sha256": {key: row[key] for key in
                                         ("issue_sha256", "source_sha256", "tests_sha256")},
                "baseline_red": baseline_code != 0,
                "agent_status": result.status,
                "post_repair_tests_passed": test_ok,
                "failure_type": result.failure_type,
                "failure_reason_code": _failure_reason_code(result),
                "model_failure_diagnostic": _model_failure_diagnostic(result),
                "budget_reason_code": _budget_reason_code(result),
                "steps": result.steps,
                "tokens": result.tokens,
            "provider_requests": model.per_fixture_provider_requests[fixture_id],
            "max_input_token_upper_bound": model.max_input_bound_by_fixture[fixture_id],
                "elapsed_ms": elapsed_ms,
                "budget_diagnostics": _budget_diagnostics(task, result, elapsed_ms),
                "budget_timeline_status": "captured" if budget_timeline else "unavailable",
                "budget_timeline": budget_timeline,
                "suggest_tests_elapsed_ms": suggest_ms,
                "patch_sha256": hashlib.sha256(result.diff.encode()).hexdigest() if result.diff else None,
                "tool_names": tool_names,
                "cost_cny_estimate": round(model.per_fixture_cost[fixture_id], 8),
            })
    budget_exceeded_count = sum(item["agent_status"] == "budget_exceeded" for item in rows)
    status = _classify_run_status(rows, model.provider_requests)
    report = {
        "schema_version": 1,
        "suite_id": manifest["suite_id"],
        "status": status,
        "run_id": run_id,
        "source_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                                         check=True, capture_output=True, text=True).stdout.strip(),
        "manifest_sha256": manifest_sha,
        "run_scope": "full_frozen_suite" if len(rows) == len(all_rows) else "selected_frozen_subset",
        "selected_fixture_ids_sha256": hashlib.sha256(
            "\n".join(sorted(selected_ids)).encode("utf-8")).hexdigest(),
        "frozen_suite_fixture_count": len(all_rows),
        "evidence_kind": "live_model_synthetic_non_blind",
        "synthetic_only": True,
        "blind": False,
        "fixture_count": len(rows),
        "baseline_red_count": sum(item["baseline_red"] for item in rows),
        "post_repair_test_pass_count": sum(item["post_repair_tests_passed"] for item in rows),
        "normal_agent_completion_count": sum(
            item["agent_status"] == "success" for item in rows
        ),
        "budget_exceeded_count": budget_exceeded_count,
        "test_failure_count": sum(not item["post_repair_tests_passed"] for item in rows),
        "test_pass_rate_on_frozen_fixtures": round(
            sum(item["post_repair_tests_passed"] for item in rows) / len(rows), 4),
        "model": config.model,
        "model_calls": model.provider_requests,
        "blocked_requests_by_reason": model.blocked_requests_by_reason,
        "input_tokens": model.total_input_tokens,
        "output_tokens": model.total_output_tokens,
        "estimated_cost_cny": round(model.total_cost_cny, 8),
        "project_cap_cny": CAP_CNY,
        "run_cap_cny": run_reserve_cny,
        "historical_spend_cny": round(budget["historical_spend_cny"], 8),
        "previous_cp12_run_cny": round(budget["previous_cp12_run_cny"], 8),
        "prior_spend_cny": round(budget["prior_spend_cny"], 8),
        "remaining_run_cap_cny": round(budget["remaining_cap_cny"], 8),
        "remaining_cap_after_run_cny": round(
            budget["remaining_cap_cny"] - model.total_cost_cny, 8),
        "provider_balance_sufficient_for_run_reserve": balance_cny >= run_reserve_cny,
        "provider_balance_source": ("user_confirmed" if confirmed_balance_cny is not None
                                     else "live_deepseek_balance_api"),
        "worst_case_reserve_cny": run_reserve_cny,
        "cases": rows,
        "sample_boundary": ("12 frozen public synthetic, non-blind fixtures. Test pass rate is not gold correctness or production generalization."
                            if len(rows) == len(all_rows) else
                            f"Selected {len(rows)} of 12 frozen public synthetic, non-blind fixtures; not a full-suite score."),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    settle_budget_run(ledger_path, run_id, output, model.total_cost_cny)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dotenv", type=Path, default=Path(os.environ.get(
        "CODEPILOT_DOTENV", ROOT / ".env")))
    parser.add_argument("--output", type=Path, default=ROOT / "reports/cp12-live-model.json")
    parser.add_argument("--preflight-only", action="store_true",
                        help="validate ledger and provider reserve without model calls")
    parser.add_argument("--fixture-ids", nargs="+",
                        help="optional unique subset of frozen synthetic fixture IDs")
    parser.add_argument("--confirmed-balance-cny", type=float,
                        help="use a balance explicitly confirmed by the user when API preflight is blocked")
    parser.add_argument("--record-completed-report", type=Path,
                        help="account an already completed CP12 report in the ignored local ledger")
    args = parser.parse_args()
    try:
        if args.record_completed_report:
            record_completed_run(BUDGET_LEDGER, args.record_completed_report.resolve())
            budget = load_budget_ledger()
            print(json.dumps({"status": "passed", "recorded_completed_runs_cny":
                              round(budget["completed_runs_cny"], 8),
                              "remaining_cap_cny": round(budget["remaining_cap_cny"], 8),
                              "model_calls": 0}, ensure_ascii=False))
            return 0
        if args.preflight_only:
            manifest, _ = _check_manifest()
            all_ids = {row["fixture_id"] for row in manifest["fixtures"]}
            selected = all_ids if args.fixture_ids is None else set(args.fixture_ids)
            if (not selected or not selected <= all_ids or
                    (args.fixture_ids is not None and len(args.fixture_ids) != len(selected))):
                raise ValueError("--fixture-ids must be unique frozen fixture IDs")
            reserve = reserve_for_fixture_count(len(selected))
            budget = load_budget_ledger(required_reserve_cny=reserve)
            config = ModelConfig.from_env(args.dotenv.resolve())
            if len(selected) == len(all_ids):
                check_provider_balance(config, args.confirmed_balance_cny)
            else:
                check_provider_balance(config, args.confirmed_balance_cny,
                                       required_balance_cny=reserve)
            print(json.dumps({
                "status": "passed",
                "project_cap_cny": CAP_CNY,
                "prior_spend_cny": round(budget["prior_spend_cny"], 8),
                "remaining_run_cap_cny": round(budget["remaining_cap_cny"], 8),
                "selected_fixture_count": len(selected),
                "run_reserve_cny": reserve,
                "balance_source": ("user_confirmed" if args.confirmed_balance_cny is not None
                                   else "live_deepseek_balance_api"),
                "model_calls": 0,
            }, ensure_ascii=False))
            return 0
        report = run(args.output.resolve(), args.dotenv.resolve(),
                     confirmed_balance_cny=args.confirmed_balance_cny,
                     fixture_ids=set(args.fixture_ids) if args.fixture_ids is not None else None)
    except Exception as exc:
        failure = {"status": "failed", "failure_type": type(exc).__name__,
                   "model_calls": getattr(locals().get("model"), "provider_requests", 0)}
        if isinstance(exc, ValidationError):
            failure["validation_fields"] = [
                {"loc": [str(part) for part in item.get("loc", ())],
                 "type": str(item.get("type", "unknown"))}
                for item in exc.errors(include_url=False)
            ]
        print(json.dumps(failure, ensure_ascii=False))
        return 2
    print(json.dumps({key: report[key] for key in (
        "status", "fixture_count", "baseline_red_count", "post_repair_test_pass_count",
        "input_tokens", "output_tokens", "estimated_cost_cny", "run_cap_cny")},
        ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
