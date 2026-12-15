from types import SimpleNamespace
from typing import Any

import pytest

from codepilot.config import ModelConfig
from codepilot.model import ModelClient, ModelClientError, ModelResponseError
from codepilot.schemas import ChatMessage
from codepilot.tools.demo import DEMO_TOOL_SPECS, execute_demo_tool


class FakeCompletions:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.request: dict[str, Any] | None = None

    def create(self, **kwargs: Any) -> Any:
        self.request = kwargs
        if self.error:
            raise self.error
        return self.response


def fake_sdk(completions: FakeCompletions) -> Any:
    return SimpleNamespace(chat=SimpleNamespace(completions=completions))


def model_config() -> ModelConfig:
    return ModelConfig(
        model="test-model",
        api_key="test-key",
        timeout_seconds=15,
        max_completion_tokens=128,
    )


def test_builds_sdk_client_with_connection_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_openai(**kwargs: Any) -> Any:
        captured.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr("codepilot.model.OpenAI", fake_openai)
    config = ModelConfig(
        model="test-model",
        api_key="secret-key",
        base_url="https://example.test/v1",
        timeout_seconds=15,
    )

    ModelClient(config)

    assert captured == {
        "api_key": "secret-key",
        "base_url": "https://example.test/v1",
        "timeout": 15.0,
        "max_retries": 0,
    }


def test_returns_text_and_forwards_request_settings() -> None:
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="done", tool_calls=[]))],
        usage=SimpleNamespace(prompt_tokens=11, completion_tokens=4),
    )
    completions = FakeCompletions(response=response)
    client = ModelClient(model_config(), sdk_client=fake_sdk(completions))

    reply = client.complete(
        [ChatMessage(role="user", content="hello")], max_completion_tokens=7
    )

    assert reply.text == "done"
    assert reply.tool_calls == []
    assert reply.input_tokens == 11
    assert reply.output_tokens == 4
    assert completions.request == {
        "model": "test-model",
        "messages": [{"role": "user", "content": "hello"}],
        "max_completion_tokens": 7,
    }


def test_deepseek_uses_max_tokens_chat_completion_parameter() -> None:
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="done", tool_calls=[]))],
        usage=SimpleNamespace(prompt_tokens=11, completion_tokens=4),
    )
    config = model_config().model_copy(
        update={"model": "deepseek-v4-flash", "base_url": "https://api.deepseek.com"}
    )
    completions = FakeCompletions(response=response)
    client = ModelClient(config, sdk_client=fake_sdk(completions))

    client.complete(
        [ChatMessage(role="user", content="hello")], max_completion_tokens=7
    )

    assert completions.request["max_tokens"] == 7
    assert "max_completion_tokens" not in completions.request


def test_returns_cached_input_token_usage() -> None:
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=[]))],
        usage=SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=8,
            prompt_tokens_details=SimpleNamespace(cached_tokens=60),
        ),
    )
    client = ModelClient(model_config(), sdk_client=fake_sdk(FakeCompletions(response)))

    reply = client.complete([ChatMessage(role="user", content="hello")])

    assert reply.input_tokens == 100
    assert reply.cached_input_tokens == 60
    assert reply.output_tokens == 8


def test_reads_legacy_provider_cache_usage_field() -> None:
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=[]))],
        usage=SimpleNamespace(
            prompt_tokens=20,
            completion_tokens=2,
            prompt_cache_hit_tokens=7,
        ),
    )
    client = ModelClient(model_config(), sdk_client=fake_sdk(FakeCompletions(response)))

    assert client.complete([ChatMessage(role="user", content="hello")]).cached_input_tokens == 7


def test_serializes_developer_message_as_system_for_chat_completions() -> None:
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="done", tool_calls=[]))]
    )
    completions = FakeCompletions(response=response)
    client = ModelClient(model_config(), sdk_client=fake_sdk(completions))

    client.complete([ChatMessage(role="developer", content="instructions")])

    assert completions.request["messages"] == [
        {"role": "system", "content": "instructions"}
    ]


def test_returns_structured_tool_call() -> None:
    raw_call = SimpleNamespace(
        id="call-1",
        function=SimpleNamespace(
            name="calculator",
            arguments='{"operation":"add","left":2.0,"right":3.0}',
        ),
    )
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[raw_call]))
        ]
    )
    completions = FakeCompletions(response=response)
    client = ModelClient(model_config(), sdk_client=fake_sdk(completions))

    reply = client.complete(
        [ChatMessage(role="user", content="add 2 and 3")], DEMO_TOOL_SPECS
    )

    assert reply.tool_calls[0].name == "calculator"
    assert reply.tool_calls[0].arguments["left"] == 2.0
    assert execute_demo_tool(reply.tool_calls[0]) == 5.0
    assert completions.request["tool_choice"] == "auto"
    assert completions.request["tools"][0]["function"]["name"] == "calculator"


def test_preserves_provider_reasoning_content_for_followup_requests() -> None:
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=None,
                    reasoning_content="analysis-token-keep",
                    tool_calls=[
                        SimpleNamespace(
                            id="call-1",
                            function=SimpleNamespace(
                                name="calculator",
                                arguments='{"operation":"add","left":1,"right":2}',
                            ),
                        )
                    ],
                )
            )
        ]
    )
    client = ModelClient(model_config(), sdk_client=fake_sdk(FakeCompletions(response)))

    reply = client.complete([ChatMessage(role="user", content="add")], DEMO_TOOL_SPECS)
    assistant_message = reply.to_assistant_message().to_api_dict()

    assert assistant_message["reasoning_content"] == "analysis-token-keep"
    assert assistant_message["tool_calls"][0]["id"] == "call-1"


def test_rejects_invalid_tool_arguments_json() -> None:
    raw_call = SimpleNamespace(
        id="call-1",
        function=SimpleNamespace(name="echo", arguments="not-json"),
    )
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[raw_call]))
        ]
    )
    client = ModelClient(
        model_config(), sdk_client=fake_sdk(FakeCompletions(response=response))
    )

    with pytest.raises(ModelResponseError, match="not valid JSON") as error:
        client.complete([ChatMessage(role="user", content="echo")])

    assert error.value.retryable is True
    assert error.value.diagnostic == {
        "failure_reason_code": "malformed_tool_arguments",
        "retryable": True,
    }


def test_accepts_literal_newlines_in_tool_argument_strings() -> None:
    raw_call = SimpleNamespace(
        id="call-multiline",
        function=SimpleNamespace(
            name="echo", arguments='{"text":"first line\nsecond line"}'
        ),
    )
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[raw_call]))
        ]
    )
    client = ModelClient(
        model_config(), sdk_client=fake_sdk(FakeCompletions(response=response))
    )

    reply = client.complete([ChatMessage(role="user", content="echo")])

    assert reply.tool_calls[0].arguments == {"text": "first line\nsecond line"}


def test_preserves_unescaped_windows_paths_in_tool_arguments() -> None:
    raw_call = SimpleNamespace(
        id="call-windows-path",
        function=SimpleNamespace(
            name="echo", arguments=r'{"path":"src\odd.py"}'
        ),
    )
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[raw_call]))
        ]
    )
    client = ModelClient(
        model_config(), sdk_client=fake_sdk(FakeCompletions(response=response))
    )

    reply = client.complete([ChatMessage(role="user", content="echo")])

    assert reply.tool_calls[0].arguments == {"path": r"src\odd.py"}


def test_wraps_sdk_errors() -> None:
    client = ModelClient(
        model_config(),
        sdk_client=fake_sdk(FakeCompletions(error=TimeoutError("late"))),
    )

    with pytest.raises(ModelClientError, match="model request failed"):
        client.complete([ChatMessage(role="user", content="hello")])


def test_model_errors_include_provider_status_without_api_key() -> None:
    class ProviderError(Exception):
        status_code = 422

    client = ModelClient(
        model_config(),
        sdk_client=fake_sdk(
            FakeCompletions(error=ProviderError("invalid role test-key"))
        ),
    )

    with pytest.raises(ModelClientError) as error:
        client.complete([ChatMessage(role="user", content="hello")])

    assert "HTTP 422" in str(error.value)
    assert "test-key" not in str(error.value)
    assert error.value.diagnostic == {"error_class": "ProviderError", "http_status": 422,
                                      "retryable": False}


def test_model_error_diagnostic_excludes_provider_body_and_credentials():
    class ProviderError(Exception):
        status_code = 503

    client = ModelClient(
        model_config(),
        sdk_client=fake_sdk(FakeCompletions(
            error=ProviderError("private provider body sk-1234567890abcdef")
        )),
    )

    with pytest.raises(ModelClientError) as caught:
        client.complete([ChatMessage(role="user", content="hello")])

    assert caught.value.diagnostic == {"error_class": "ProviderError", "http_status": 503,
                                       "retryable": True}
    assert "private provider body" not in str(caught.value.diagnostic)
    assert "1234567890abcdef" not in str(caught.value.diagnostic)


def test_model_errors_redact_deepseek_style_key() -> None:
    exposed = "sk-1234567890abcdef_secret"
    client = ModelClient(
        model_config(),
        sdk_client=fake_sdk(FakeCompletions(error=RuntimeError(exposed))),
    )

    with pytest.raises(ModelClientError) as error:
        client.complete([ChatMessage(role="user", content="hello")])

    assert exposed not in str(error.value)
    assert "[redacted]" in str(error.value)


@pytest.mark.parametrize(("status", "retryable"), [(429, True), (503, True), (422, False)])
def test_model_error_marks_only_transient_status_retryable(status, retryable) -> None:
    error = RuntimeError("synthetic provider failure")
    error.status_code = status
    client = ModelClient(
        model_config(),
        sdk_client=fake_sdk(FakeCompletions(error=error)),
    )

    with pytest.raises(ModelClientError) as caught:
        client.complete([ChatMessage(role="user", content="synthetic request")])

    assert caught.value.retryable is retryable


def test_input_token_upper_bound_refuses_request_before_network() -> None:
    completions = FakeCompletions()
    client = ModelClient(
        model_config(),
        sdk_client=fake_sdk(completions),
        max_input_tokens_per_request=3_000,
    )

    with pytest.raises(ModelClientError, match="request was not sent"):
        client.complete([ChatMessage(role="user", content="汉" * 1_000)])

    assert completions.request is None
    assert client.last_input_token_upper_bound > 3_000



def test_deepseek_tool_history_omits_only_unreplayable_text_turn():
    response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=[]))])
    completions = FakeCompletions(response=response)
    config = ModelConfig(model="deepseek-v4-flash", api_key="test-key", base_url="https://api.deepseek.com")
    client = ModelClient(config, sdk_client=fake_sdk(completions))
    client.complete([
        ChatMessage(role="user", content="repair"),
        ChatMessage(role="assistant", content="Earlier assistant response compacted."),
        ChatMessage(role="developer", content="continue"),
        ChatMessage(role="assistant", content="pending", reasoning_content="fixture"),
    ], DEMO_TOOL_SPECS)
    assert [m["content"] for m in completions.request["messages"]] == ["repair","continue","pending"]


def test_direct_json_does_not_change_agent_defaults():
    response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="{}", tool_calls=[]))])
    completions = FakeCompletions(response=response)
    client = ModelClient(ModelConfig(model="deepseek-v4-flash", api_key="test-key"), sdk_client=fake_sdk(completions))
    messages = [ChatMessage(role="user", content="json")]
    client.complete(messages, direct_json=True)
    assert completions.request["response_format"]["type"] == "json_object"
    assert completions.request["extra_body"]["thinking"]["type"] == "disabled"
    with pytest.raises(ValueError):
        client.complete(messages, DEMO_TOOL_SPECS, direct_json=True)
    client.complete(messages)
    assert "response_format" not in completions.request
    assert "extra_body" not in completions.request


@pytest.mark.parametrize("error", [TimeoutError(), ConnectionError()])
def test_unknown_transport_outcome_not_retried(error):
    client = ModelClient(model_config(), sdk_client=fake_sdk(FakeCompletions(error=error)))
    with pytest.raises(ModelClientError) as caught:
        client.complete([ChatMessage(role="user", content="synthetic")])
    assert not caught.value.retryable
