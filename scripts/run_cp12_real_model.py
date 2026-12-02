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
from pathlib import Path
from typing import Sequence
from urllib.parse import urlsplit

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
CAP_CNY = 10.0
BUDGET_LEDGER = ROOT / "reports" / "cp12-budget-ledger.local.json"
MAX_TOKENS_PER_FIXTURE = 36_000
# Conservative CNY rates from current DeepSeek Flash list prices, converted at
# ¥7.5 per USD. Cached-input discounts are intentionally ignored.
INPUT_CNY_PER_TOKEN = 0.00000225
OUTPUT_CNY_PER_TOKEN = 0.000009
# A fixture's combined input + output is capped at 12,000 tokens. Reserve each
# token at the higher rate so the estimate remains conservative if prices move.
MAX_CNY_PER_TOKEN = max(INPUT_CNY_PER_TOKEN, OUTPUT_CNY_PER_TOKEN)
FIXTURE_RESERVE_CNY = MAX_TOKENS_PER_FIXTURE * MAX_CNY_PER_TOKEN
TOTAL_RESERVE_CNY = FIXTURE_RESERVE_CNY * 12
ALLOWED_MODELS = {"deepseek-flash", "deepseek-v4-flash", "deepseek-v4-flash-vision-exp"}


def load_budget_ledger(path: Path = BUDGET_LEDGER) -> dict:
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
    prior_spend = historical + previous_run
    remaining = CAP_CNY - prior_spend
    if not math.isclose(recorded_remaining, remaining, rel_tol=0, abs_tol=1e-8):
        raise ValueError("CP12 ledger remaining cap does not match its source amounts")
    if remaining <= 0 or TOTAL_RESERVE_CNY > remaining:
        raise ValueError("CP12 full-run reserve exceeds remaining project cap")
    return {
        "historical_spend_cny": historical,
        "previous_cp12_run_cny": previous_run,
        "prior_spend_cny": prior_spend,
        "remaining_cap_cny": remaining,
    }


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

    def _block(self, reason: str, message: str) -> None:
        self.blocked_requests_by_reason[reason] = (
            self.blocked_requests_by_reason.get(reason, 0) + 1
        )
        raise ModelClientError(message)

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
            self._block("fixture_token_cap", "CP12 per-fixture token cap reached; request was not sent")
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
                           confirmed_balance_cny: float | None = None) -> float:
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
        if not math.isfinite(balance) or balance < TOTAL_RESERVE_CNY:
            raise ValueError("confirmed DeepSeek balance cannot cover CP12 full-run reserve")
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
            if balance < TOTAL_RESERVE_CNY:
                raise ValueError("DeepSeek balance cannot cover CP12 full-run reserve; no model call sent")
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
    return hashlib.sha256(path.read_bytes()).hexdigest()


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
        confirmed_balance_cny: float | None = None) -> dict:
    if output.exists():
        raise FileExistsError("refusing to overwrite output report")
    # Historical spend consumes the same project cap as this run.
    budget = load_budget_ledger(ledger_path)
    manifest, manifest_sha = _check_manifest()
    config = ModelConfig.from_env(dotenv)
    balance_cny = check_provider_balance(config, confirmed_balance_cny)
    client = ModelClient(config, max_input_tokens_per_request=24_000)
    model = BudgetedModel(client, cap_cny=budget["remaining_cap_cny"])
    rows = []
    (ROOT / ".tmp").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cp12-real-model-", dir=ROOT / ".tmp") as temp_name:
        run_root = Path(temp_name).resolve()
        prepared = []
        for row in manifest["fixtures"]:
            fixture_id = row["fixture_id"]
            source_repo = _make_source(run_root, row)
            baseline_code = _baseline(source_repo)
            if baseline_code == 0:
                raise ValueError("a frozen CP12 baseline unexpectedly passed; no model calls sent")
            workspace = WorkspaceManager(run_root / "workspaces").prepare(source_repo, fixture_id)
            command = [sys.executable, "-m", "pytest", "--rootdir", str(workspace.path),
                       "-q", "-p", "no:cacheprovider", "tests"]
            prepared.append((row, baseline_code, workspace, command))

        for row, baseline_code, workspace, command in prepared:
            fixture_id = row["fixture_id"]
            model.select_fixture(fixture_id)
            issue = _safe_path(row["issue_path"]).read_text(encoding="utf-8")
            task = Task(
                repo_path=workspace.path,
                instruction=f"{issue}\n请修复此合成仓库，并运行测试。不得读取仓库外的文件。",
                test_command=command,
                skill_id="pytest-failure-triage",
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
    failed_fixtures = sum(item["agent_status"] == "failed" for item in rows)
    status = "failed_before_model_calls" if model.provider_requests == 0 else (
        "completed_with_failures" if failed_fixtures else "completed"
    )
    report = {
        "schema_version": 1,
        "suite_id": manifest["suite_id"],
        "status": status,
        "source_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                                         check=True, capture_output=True, text=True).stdout.strip(),
        "manifest_sha256": manifest_sha,
        "evidence_kind": "live_model_synthetic_non_blind",
        "synthetic_only": True,
        "blind": False,
        "fixture_count": len(rows),
        "baseline_red_count": sum(item["baseline_red"] for item in rows),
        "post_repair_test_pass_count": sum(item["post_repair_tests_passed"] for item in rows),
        "test_pass_rate_on_frozen_fixtures": round(
            sum(item["post_repair_tests_passed"] for item in rows) / len(rows), 4),
        "model": config.model,
        "model_calls": model.provider_requests,
        "blocked_requests_by_reason": model.blocked_requests_by_reason,
        "input_tokens": model.total_input_tokens,
        "output_tokens": model.total_output_tokens,
        "estimated_cost_cny": round(model.total_cost_cny, 8),
        "run_cap_cny": CAP_CNY,
        "historical_spend_cny": round(budget["historical_spend_cny"], 8),
        "previous_cp12_run_cny": round(budget["previous_cp12_run_cny"], 8),
        "prior_spend_cny": round(budget["prior_spend_cny"], 8),
        "remaining_run_cap_cny": round(budget["remaining_cap_cny"], 8),
        "remaining_cap_after_run_cny": round(
            budget["remaining_cap_cny"] - model.total_cost_cny, 8),
        "provider_balance_sufficient_for_full_reserve": balance_cny >= TOTAL_RESERVE_CNY,
        "provider_balance_source": ("user_confirmed" if confirmed_balance_cny is not None
                                     else "live_deepseek_balance_api"),
        "worst_case_reserve_cny": round(TOTAL_RESERVE_CNY, 6),
        "cases": rows,
        "sample_boundary": "12 frozen public synthetic, non-blind fixtures. Test pass rate is not gold correctness or production generalization.",
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dotenv", type=Path, default=Path(os.environ.get(
        "CODEPILOT_DOTENV", ROOT / ".env")))
    parser.add_argument("--output", type=Path, default=ROOT / "reports/cp12-live-model.json")
    parser.add_argument("--preflight-only", action="store_true",
                        help="validate ledger and provider reserve without model calls")
    parser.add_argument("--confirmed-balance-cny", type=float,
                        help="use a balance explicitly confirmed by the user when API preflight is blocked")
    args = parser.parse_args()
    try:
        if args.preflight_only:
            budget = load_budget_ledger()
            config = ModelConfig.from_env(args.dotenv.resolve())
            check_provider_balance(config, args.confirmed_balance_cny)
            print(json.dumps({
                "status": "passed",
                "project_cap_cny": CAP_CNY,
                "prior_spend_cny": round(budget["prior_spend_cny"], 8),
                "remaining_run_cap_cny": round(budget["remaining_cap_cny"], 8),
                "full_run_reserve_cny": round(TOTAL_RESERVE_CNY, 6),
                "balance_source": ("user_confirmed" if args.confirmed_balance_cny is not None
                                   else "live_deepseek_balance_api"),
                "model_calls": 0,
            }, ensure_ascii=False))
            return 0
        report = run(args.output.resolve(), args.dotenv.resolve(),
                     confirmed_balance_cny=args.confirmed_balance_cny)
    except Exception as exc:
        print(json.dumps({"status": "failed", "failure_type": type(exc).__name__,
                          "model_calls": getattr(locals().get("model"), "provider_requests", 0)},
                         ensure_ascii=False))
        return 2
    print(json.dumps({key: report[key] for key in (
        "status", "fixture_count", "baseline_red_count", "post_repair_test_pass_count",
        "input_tokens", "output_tokens", "estimated_cost_cny", "run_cap_cny")},
        ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
