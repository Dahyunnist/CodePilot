from types import SimpleNamespace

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


def test_full_run_reserve_covers_worst_rate_for_all_fixtures():
    assert runner.MAX_CNY_PER_TOKEN == max(
        runner.INPUT_CNY_PER_TOKEN, runner.OUTPUT_CNY_PER_TOKEN
    )
    assert runner.TOTAL_RESERVE_CNY == pytest.approx(
        12 * MAX_TOKENS_PER_FIXTURE * runner.MAX_CNY_PER_TOKEN
    )
    assert runner.TOTAL_RESERVE_CNY <= runner.CAP_CNY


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


def test_budget_diagnostics_report_effective_caps_without_content():
    task = Task(
        repo_path="E:/synthetic",
        instruction="synthetic task",
        test_command=["python", "-m", "pytest"],
        skill_id="pytest-failure-triage",
        max_steps=10,
        max_test_attempts=3,
        max_elapsed_seconds=180,
        max_total_tokens=36_000,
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
            "max_total_tokens_effective": 18_000,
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
