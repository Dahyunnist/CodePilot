from types import SimpleNamespace
import json

import pytest

from codepilot.model import ModelClientError
from codepilot.config import ModelConfig
from codepilot.schemas import ChatMessage, ModelReply
from scripts import run_cp12_real_model as runner
from scripts.run_cp12_real_model import BudgetedModel, MAX_TOKENS_PER_FIXTURE
from codepilot.schemas import Task


class FakeClient:
    def __init__(self, *, reply=None):
        self.config = SimpleNamespace(max_completion_tokens=512)
        self.reply = reply or ModelReply(input_tokens=100, output_tokens=20)
        self.calls = 0

    def complete(self, messages, tools=(), *, max_completion_tokens=None):
        self.calls += 1
        return self.reply


def test_budgeted_model_blocks_request_that_cannot_fit_fixture_token_cap():
    client = FakeClient()
    model = BudgetedModel(client)
    model.select_fixture("synthetic-01-example")
    model.per_fixture_tokens["synthetic-01-example"] = MAX_TOKENS_PER_FIXTURE

    with pytest.raises(ModelClientError, match="per-fixture token cap"):
        model.complete([ChatMessage(role="user", content="repair")])

    assert client.calls == 0
    assert model.provider_requests == 0
    assert model.blocked_requests_by_reason == {"fixture_token_cap": 1}


def test_budgeted_model_stops_before_exceeding_cny_cap():
    client = FakeClient()
    model = BudgetedModel(client, cap_cny=0.0001)
    model.select_fixture("synthetic-01-example")

    with pytest.raises(ModelClientError, match="CNY budget cap"):
        model.complete([ChatMessage(role="user", content="repair")])

    assert client.calls == 0
    assert model.provider_requests == 0
    assert model.blocked_requests_by_reason == {"run_cost_cap": 1}


def test_full_run_reserve_covers_worst_rate_for_all_fixtures(tmp_path):
    assert runner.MAX_CNY_PER_TOKEN == max(
        runner.INPUT_CNY_PER_TOKEN, runner.OUTPUT_CNY_PER_TOKEN
    )
    assert runner.TOTAL_RESERVE_CNY == pytest.approx(
        12 * MAX_TOKENS_PER_FIXTURE * runner.MAX_CNY_PER_TOKEN
    )
    ledger = {
        "schema_version": 1, "currency": "CNY", "project_cap_cny": 30.0,
        "historical_spend_cny": 3.0, "previous_cp12_run_cny": 1.0,
        "remaining_cap_cny": 26.0,
        "sources": [{"sha256": "a" * 64}, {"sha256": "b" * 64}],
    }
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps(ledger), encoding="utf-8")
    budget = runner.load_budget_ledger(path)
    assert budget["remaining_cap_cny"] == pytest.approx(26.0)
    assert runner.TOTAL_RESERVE_CNY <= budget["remaining_cap_cny"]


def test_selected_fixture_reserve_scales_to_frozen_subset_without_duplicate_ids():
    assert runner.reserve_for_fixture_count(7) == pytest.approx(3.024)
    with pytest.raises(ValueError):
        runner.reserve_for_fixture_count(0)
    with pytest.raises(ValueError):
        runner.reserve_for_fixture_count(13)


def test_budget_ledger_rejects_remaining_cap_mismatch(tmp_path):
    ledger = {
        "schema_version": 1,
        "currency": "CNY",
        "project_cap_cny": 30.0,
        "historical_spend_cny": 3.0,
        "previous_cp12_run_cny": 1.0,
        "remaining_cap_cny": 10.0,
        "sources": [{"sha256": "a" * 64}, {"sha256": "b" * 64}],
    }
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps(ledger), encoding="utf-8")

    with pytest.raises(ValueError, match="remaining cap does not match"):
        runner.load_budget_ledger(path)


def test_pending_reservation_blocks_repeat_and_settlement_charges_actual_cost(tmp_path):
    ledger = {
        "schema_version": 1, "currency": "CNY", "project_cap_cny": 30.0,
        "historical_spend_cny": 3.0, "previous_cp12_run_cny": 1.0,
        "remaining_cap_cny": 26.0,
        "sources": [{"sha256": "a" * 64}, {"sha256": "b" * 64}],
        "completed_runs": [], "pending_run": None,
    }
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps(ledger), encoding="utf-8")

    runner.reserve_budget_run(path, "run-one", "run-one.json")
    with pytest.raises(ValueError, match="unsettled run reservation"):
        runner.load_budget_ledger(path)

    report = tmp_path / "run-one.json"
    report.write_text('{"suite_id":"test"}', encoding="utf-8")
    runner.settle_budget_run(path, "run-one", report, 0.25)
    budget = runner.load_budget_ledger(path)
    assert budget["completed_runs_cny"] == pytest.approx(0.25)
    assert budget["remaining_cap_cny"] == pytest.approx(25.75)


def test_subset_run_reserves_only_selected_fixture_peak_cost(tmp_path):
    ledger = {
        "schema_version": 1, "currency": "CNY", "project_cap_cny": 30.0,
        "historical_spend_cny": 27.5, "previous_cp12_run_cny": 0.0,
        "remaining_cap_cny": 2.5,
        "sources": [{"sha256": "a" * 64}, {"sha256": "b" * 64}],
        "completed_runs": [], "pending_run": None,
    }
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps(ledger), encoding="utf-8")

    with pytest.raises(ValueError, match="selected-run reserve"):
        runner.load_budget_ledger(path)
    budget = runner.load_budget_ledger(path, required_reserve_cny=2.268)
    assert budget["remaining_cap_cny"] == pytest.approx(2.5)
    runner.reserve_budget_run(path, "subset", "subset.json", reserve_cny=2.268)
    pending = json.loads(path.read_text(encoding="utf-8"))["pending_run"]
    assert pending["reserve_cny"] == pytest.approx(2.268)


def test_settlement_rejects_cost_above_reserved_amount(tmp_path):
    ledger = {
        "schema_version": 1, "currency": "CNY", "project_cap_cny": 30.0,
        "historical_spend_cny": 3.0, "previous_cp12_run_cny": 1.0,
        "remaining_cap_cny": 26.0,
        "sources": [{"sha256": "a" * 64}, {"sha256": "b" * 64}],
        "completed_runs": [], "pending_run": None,
    }
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps(ledger), encoding="utf-8")
    runner.reserve_budget_run(path, "run-one", "run-one.json")
    report = tmp_path / "run-one.json"
    report.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="exceeds its reserved bound"):
        runner.settle_budget_run(path, "run-one", report,
                                 runner.TOTAL_RESERVE_CNY + 0.01)


def test_budget_failure_is_not_reported_as_success_and_reason_is_sanitized():
    result = SimpleNamespace(
        status="budget_exceeded",
        error="conversation context budget exceeded",
    )
    row = {"agent_status": "budget_exceeded", "post_repair_tests_passed": True}

    assert runner._budget_reason_code(result) == "conversation_context_limit"
    assert runner._classify_run_status([row], provider_requests=4) == "completed_with_failures"
    assert runner._classify_run_status([row], provider_requests=0) == "failed_before_model_calls"


def test_builtin_skills_share_the_global_token_cap():
    from codepilot.skills import get_skill

    skill = get_skill("synthetic-repair-eval")
    assert skill.max_total_tokens == 64_000
    assert get_skill("pytest-failure-triage").max_total_tokens == 64_000
    assert get_skill("api-contract-check").max_total_tokens == 64_000


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("model request failed (APIConnectionError): blocked", "provider_connection_error"),
        ("model request failed (RateLimitError, HTTP 429): limited", "provider_rate_limited"),
        ("model returned no choices", "invalid_model_response"),
        ("上次模型请求中断，响应结果未知；为避免重复计费，未自动重发",
         "model_response_state_uncertain_no_retry"),
        ("unknown", "model_request_error_unclassified"),
    ],
)
def test_model_failure_reason_is_sanitized(error, expected):
    result = SimpleNamespace(status="failed", failure_type="model", error=error)
    assert runner._failure_reason_code(result) == expected


def test_model_failure_diagnostic_keeps_class_and_status_but_drops_body_and_secrets():
    result = SimpleNamespace(status="failed", failure_type="model",
                             error="model request failed (APIConnectionError, HTTP 503): "
                                   "https://host.invalid/path?token=do-not-store")
    diagnostic = runner._model_failure_diagnostic(result)
    assert diagnostic == {"error_class": "APIConnectionError", "http_status": 503,
                          "retryable": None,
                          "failure_reason_code": "provider_server_error"}
    assert "do-not-store" not in str(diagnostic)


def test_model_failure_diagnostic_prefers_structured_transport_metadata():
    result = SimpleNamespace(
        status="failed", failure_type="model", error="redacted",
        model_failure_diagnostic={"error_class": "APITimeoutError", "http_status": 504,
                                  "retryable": True},
    )
    assert runner._failure_reason_code(result) == "provider_timeout"
    assert runner._model_failure_diagnostic(result) == {
        "error_class": "APITimeoutError", "http_status": 504, "retryable": True,
        "failure_reason_code": "provider_timeout",
    }


def test_preflight_only_reports_budget_gate_without_running_model(monkeypatch, capsys):
    import json
    import sys

    monkeypatch.setattr(sys, "argv", ["run_cp12_real_model.py", "--preflight-only",
                                      "--confirmed-balance-cny", "28.87"])
    monkeypatch.setattr(runner.ModelConfig, "from_env", lambda _path: object())
    monkeypatch.setattr(runner, "check_provider_balance", lambda *_args, **_kwargs: 28.87)
    monkeypatch.setattr(runner, "load_budget_ledger", lambda *_args, **_kwargs: {
        "prior_spend_cny": 4.0, "remaining_cap_cny": 26.0,
    })
    monkeypatch.setattr(runner, "run", lambda *_args, **_kwargs: pytest.fail("model run started"))

    assert runner.main() == 0
    output = json.loads(capsys.readouterr().out)
    assert output == {
        "status": "passed",
        "project_cap_cny": 30.0,
        "prior_spend_cny": 4.0,
        "remaining_run_cap_cny": 26.0,
        "selected_fixture_count": 12,
        "run_reserve_cny": 5.184,
        "balance_source": "user_confirmed",
        "model_calls": 0,
    }


def test_budgeted_model_tracks_actual_usage_without_saving_input_text():
    client = FakeClient(reply=ModelReply(input_tokens=100, output_tokens=20))
    model = BudgetedModel(client)
    model.select_fixture("synthetic-01-example")
    model.complete([ChatMessage(role="user", content="synthetic sentinel text")])

    assert model.provider_requests == 1
    assert model.total_input_tokens == 100
    assert model.total_output_tokens == 20
    assert model.total_cost_cny == pytest.approx(0.000405)
    assert "synthetic sentinel text" not in repr(model.__dict__)


def test_live_balance_reads_only_cny_and_uses_approved_endpoint(monkeypatch):
    config = ModelConfig(model="deepseek-v4-flash", api_key="test-secret",
                         base_url="https://api.deepseek.com")

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"is_available":true,"balance_infos":[{"currency":"CNY","total_balance":"28.87"}]}'

    seen = {}

    def fake_urlopen(request, timeout):
        seen["url"] = request.full_url
        seen["authorization"] = request.get_header("Authorization")
        seen["timeout"] = timeout
        return Response()

    monkeypatch.setattr(runner.urllib.request, "urlopen", fake_urlopen)

    assert runner.check_provider_balance(config) == 28.87
    assert seen == {
        "url": "https://api.deepseek.com/user/balance",
        "authorization": "Bearer test-secret",
        "timeout": 15,
    }


def test_user_confirmed_balance_covers_reserve_without_network(monkeypatch):
    config = ModelConfig(model="deepseek-v4-flash", api_key="test-secret",
                         base_url="https://api.deepseek.com")

    def unexpected_urlopen(*_args, **_kwargs):
        pytest.fail("confirmed balance must not make a provider request")

    monkeypatch.setattr(runner.urllib.request, "urlopen", unexpected_urlopen)
    assert runner.check_provider_balance(config, 28.87) == 28.87

    with pytest.raises(ValueError, match="cannot cover selected CP12 reserve"):
        runner.check_provider_balance(config, 1.0)


def test_budget_diagnostics_report_effective_caps_without_content():
    task = Task(
        repo_path="E:/synthetic",
        instruction="synthetic task",
        test_command=["python", "-m", "pytest"],
        skill_id="pytest-failure-triage",
        max_steps=10,
        max_test_attempts=3,
        max_elapsed_seconds=180,
        max_total_tokens=48_000,
    )
    result = SimpleNamespace(
        tokens=14_000,
        steps=4,
        tool_results=[
            SimpleNamespace(tool_name="run_tests"),
            SimpleNamespace(tool_name="read_file"),
        ],
    )

    diagnostics = runner._budget_diagnostics(task, result, elapsed_ms=5_000)

    assert diagnostics == {
        "caps": {
            "max_total_tokens_effective": 48_000,
            "max_elapsed_seconds": 180,
            "max_steps": 10,
            "max_test_attempts": 3,
        },
        "observed": {
            "tokens": 14_000,
            "elapsed_ms": 5_000,
            "steps": 4,
            "test_attempts": 1,
        },
    }
    assert not ({"instruction", "prompt", "output", "patch", "stdout"} &
                set(diagnostics))


def test_budget_timeline_exports_numeric_allowlist_only():
    import json

    events = [{"event": "model_budget_reserved", "step": 1,
               "estimated_input_tokens": 300, "max_completion_tokens": 512, "remaining_tokens": 900,
               "messages": "SECRET_SENTINEL", "tool_arguments": {"patch": "SECRET_SENTINEL"}},
              {"event": "model_budget_reserved", "step": 2,
               "estimated_input_tokens": 450, "max_completion_tokens": 256, "remaining_tokens": 500,
               "patch": "SECRET_SENTINEL"},
              {"event": "model_finished", "step": 1, "input_tokens": 250,
               "output_tokens": 40, "content": "SECRET_SENTINEL"}]
    exported = runner.export_budget_timeline(events)
    assert exported == [
        {"step": 1, "estimated_input_tokens": 300, "max_completion_tokens": 512,
         "remaining_tokens": 900, "actual_input_tokens": 250, "actual_output_tokens": 40},
        {"step": 2, "estimated_input_tokens": 450, "max_completion_tokens": 256,
         "remaining_tokens": 500, "actual_input_tokens": None, "actual_output_tokens": None},
    ]
    assert "SECRET_SENTINEL" not in json.dumps(exported)


def test_budget_timeline_drops_malformed_nonfinite_negative_and_nonmonotonic_events():
    events = [
        {"event": "model_budget_reserved", "step": 1, "estimated_input_tokens": 1, "max_completion_tokens": 1, "remaining_tokens": 2},
        {"event": "model_budget_reserved", "step": 2, "estimated_input_tokens": -1, "max_completion_tokens": 2, "remaining_tokens": 2},
        {"event": "model_budget_reserved", "step": 3, "estimated_input_tokens": float("nan"), "max_completion_tokens": 2, "remaining_tokens": 2},
        {"event": "model_budget_reserved", "step": "4", "estimated_input_tokens": 1, "max_completion_tokens": 2, "remaining_tokens": 2},
    ]
    assert len(runner.export_budget_timeline(events)) == 1


@pytest.mark.parametrize("steps", [[1, 1], [2, 1]])
def test_budget_timeline_fails_closed_on_duplicate_or_out_of_order_steps(steps):
    events = [{"event": "model_budget_reserved", "step": step,
               "estimated_input_tokens": 1, "max_completion_tokens": 2,
               "remaining_tokens": 3} for step in steps]
    assert runner.export_budget_timeline(events) == []


def test_cli_validation_error_outputs_only_field_location_and_type(monkeypatch, capsys):
    import json
    import sys
    monkeypatch.setenv("LLM_MODEL", "synthetic")
    monkeypatch.setenv("LLM_API_KEY", "SECRET_SENTINEL")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "SECRET_SENTINEL")
    monkeypatch.setattr(sys, "argv", ["run_cp12_real_model.py", "--preflight-only"])
    monkeypatch.setattr(runner, "load_budget_ledger", lambda *_args, **_kwargs: {})

    assert runner.main() == 2
    captured = capsys.readouterr()
    assert "SECRET_SENTINEL" not in captured.out + captured.err
    output = json.loads(captured.out)
    assert output["validation_fields"] == [{"loc": ["timeout_seconds"], "type": "float_parsing"}]
    assert "input" not in output and "msg" not in output and "context" not in output
    assert output["model_calls"] == 0


def test_live_balance_fails_closed_for_unapproved_provider(monkeypatch):
    config = ModelConfig(model="deepseek-v4-flash", api_key="test-secret",
                         base_url="https://api.example.com")
    called = False

    def unexpected_urlopen(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("network should not be called")

    monkeypatch.setattr(runner.urllib.request, "urlopen", unexpected_urlopen)

    with pytest.raises(ValueError, match="approved DeepSeek API host"):
        runner.check_provider_balance(config)

    assert not called


def test_live_balance_rejects_model_with_unapproved_price_before_network(monkeypatch):
    config = ModelConfig(model="deepseek-v4-pro", api_key="test-secret",
                         base_url="https://api.deepseek.com")
    called = False

    def unexpected_urlopen(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("network should not be called")

    monkeypatch.setattr(runner.urllib.request, "urlopen", unexpected_urlopen)

    with pytest.raises(ValueError, match="approved Flash model id"):
        runner.check_provider_balance(config)

    assert not called
