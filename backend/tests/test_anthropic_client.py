"""Tests for the Anthropic client against a made up server, and for the secrecy of the key."""

import json
import logging
import re
import traceback
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest
import yaml
from fakes import request
from pydantic import SecretStr, ValidationError

from copilot.answers import build_request
from copilot.anthropic_client import AnthropicClient
from copilot.call_log import Budget, CallLog
from copilot.config import AssistantSettings
from copilot.metered_model import MeteredModel, ReplyCache
from copilot.model_client import (
    Message,
    ModelConnectionError,
    ModelError,
    ModelTimeoutError,
    OverloadedError,
    ProviderFailedError,
    RateLimitedError,
    RequestRejectedError,
    SpendLimitError,
    StopReason,
    TokenUsage,
    ToolCall,
    ToolDefinition,
    ToolResult,
)
from evaluation.prompt_records import PromptRecorder, asking

ROOT = Path(__file__).parents[2]
FAKE_KEY = "made-up-key-for-tests"

type Handler = Callable[[httpx2.Request], httpx2.Response]


def client_for(handler: Handler) -> AnthropicClient:
    http_client = httpx2.Client(transport=httpx2.MockTransport(handler))
    return AnthropicClient(SecretStr(FAKE_KEY), http_client=http_client)


def message(**changes: Any) -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [{"type": "text", "text": "Hi"}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "stop_details": None,
        "usage": {"input_tokens": 12, "output_tokens": 3, "cache_read_input_tokens": 5},
        **changes,
    }


def failure(status: int, kind: str, headers: dict[str, str] | None = None, **details: str) -> Any:
    error: dict[str, Any] = {"type": kind, "message": "Something is wrong"}
    if details:
        error["details"] = details
    return lambda _: httpx2.Response(
        status, json={"type": "error", "error": error}, headers=headers
    )


def test_request_and_reply() -> None:
    sent: list[httpx2.Request] = []

    def handle(http_request: httpx2.Request) -> httpx2.Response:
        sent.append(http_request)
        thinking = {"type": "thinking", "thinking": "", "signature": "x"}
        text = {"type": "text", "text": "Hi"}
        return httpx2.Response(200, json=message(content=[thinking, text]))

    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    result = client_for(handle).send(request().model_copy(update={"output_schema": schema}))

    assert result.text == "Hi" and result.stop_reason is StopReason.COMPLETE
    assert result.usage == TokenUsage(input_tokens=12, output_tokens=3, cache_read_tokens=5)
    # The whole body, so nothing is sent that the request does not show.
    assert json.loads(sent[0].content) == {
        "model": "claude-haiku-5-5",
        "max_tokens": 1000,
        "system": "Be brief.",
        "messages": [{"role": "user", "content": "Hello"}],
        "thinking": {"type": "disabled"},
        "output_config": {"format": {"type": "json_schema", "schema": schema}},
    }


def test_conversation_with_tools() -> None:
    """Calls go back unchanged, and their results come first in the next turn."""
    sent: list[dict[str, Any]] = []
    thinking = {"type": "thinking", "thinking": "", "signature": "x"}
    wanted = {"type": "tool_use", "id": "c1", "name": "look", "input": {"query": "lunch"}}

    def handle(http_request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(http_request.content))
        content = [thinking, {"type": "text", "text": "Let me look."}, wanted]
        return httpx2.Response(200, json=message(content=content, stop_reason="tool_use"))

    tool = ToolDefinition(name="look", description="Looks.", input_schema={"type": "object"})
    first = request().model_copy(update={"tools": (tool,)})
    client = client_for(handle)
    result = client.send(first)

    assert result.stop_reason is StopReason.TOOL_CALLS
    assert result.tool_calls == (ToolCall(id="c1", name="look", input={"query": "lunch"}),)

    turn = Message(
        role="assistant",
        text=result.text,
        tool_calls=result.tool_calls,
        provider_parts=result.provider_parts,
    )
    results = (
        ToolResult(call_id="c1", text="noon"),
        ToolResult(call_id="c2", text="no", is_error=True),
    )
    back = Message(role="user", text="Answer now.", tool_results=results)
    client.send(
        first.model_copy(
            update={"messages": (*first.messages, turn, back), "may_call_tools": False}
        )
    )

    described = [{"name": "look", "description": "Looks.", "input_schema": {"type": "object"}}]
    assert sent[0]["tools"] == sent[1]["tools"] == described
    assert "tool_choice" not in sent[0] and sent[1]["tool_choice"] == {"type": "none"}
    assert sent[1]["messages"] == [
        {"role": "user", "content": "Hello"},
        {
            "role": "assistant",
            "content": [thinking, {"type": "text", "text": "Let me look."}, wanted],
        },
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "c1", "content": "noon", "is_error": False},
                {"type": "tool_result", "tool_use_id": "c2", "content": "no", "is_error": True},
                {"type": "text", "text": "Answer now."},
            ],
        },
    ]


def test_prefix_is_only_kept_when_asked() -> None:
    sent: list[Any] = []

    def handler(http: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(http.content))
        return httpx2.Response(200, json=message())

    client = client_for(handler)
    client.send(request())
    client.send(request().model_copy(update={"keep_prefix": True}))

    plain, kept = (content["system"] for content in sent)
    assert plain == "Be brief."
    assert kept == [{"type": "text", "text": "Be brief.", "cache_control": {"type": "ephemeral"}}]


def test_effort_is_only_sent_when_it_is_set() -> None:
    bodies: list[dict[str, Any]] = []

    def answer(sent: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(sent.content))
        return httpx2.Response(200, json=message())

    client = client_for(answer)
    client.send(request())
    client.send(request().model_copy(update={"effort": "low", "thinking": "adaptive"}))

    assert "output_config" not in bodies[0]
    assert bodies[1]["output_config"] == {"effort": "low"}
    assert bodies[1]["thinking"] == {"type": "adaptive"}


@pytest.mark.parametrize(
    ("raw", "details", "expected", "detail"),
    [
        ("max_tokens", None, StopReason.CUT_OFF, None),
        ("model_context_window_exceeded", None, StopReason.CUT_OFF, None),
        ("refusal", {"type": "refusal", "category": "cyber"}, StopReason.REFUSED, "cyber"),
        ("refusal", None, StopReason.REFUSED, None),
        ("schema_enforcement_failed", None, StopReason.SCHEMA_FAILED, None),
        ("something_new", None, StopReason.OTHER, "something_new"),
    ],
)
def test_stop_reasons(raw: str, details: object, expected: StopReason, detail: str | None) -> None:
    body = message(stop_reason=raw, stop_details=details)

    result = client_for(lambda _: httpx2.Response(200, json=body)).send(request())

    assert (result.stop_reason, result.detail) == (expected, detail)


def broken(error: Exception) -> Handler:
    def handle(_: httpx2.Request) -> httpx2.Response:
        raise error

    return handle


@pytest.mark.parametrize(
    ("handler", "expected", "retry"),
    [
        (broken(httpx2.ReadTimeout("slow")), ModelTimeoutError, True),
        (broken(httpx2.ConnectError("no route")), ModelConnectionError, True),
        (failure(504, "timeout_error"), ModelTimeoutError, True),
        (failure(429, "rate_limit_error"), RateLimitedError, True),
        (
            failure(429, "rate_limit_error", error_code="enforced_spend_limit_reached"),
            SpendLimitError,
            False,
        ),
        (failure(529, "overloaded_error"), OverloadedError, True),
        (failure(503, "overloaded_error"), OverloadedError, True),
        (failure(500, "api_error"), ProviderFailedError, True),
        (failure(500, "api_error", {"x-should-retry": "false"}), ProviderFailedError, False),
        (failure(400, "invalid_request_error"), RequestRejectedError, False),
        (failure(401, "authentication_error"), RequestRejectedError, False),
        (failure(404, "not_found_error"), RequestRejectedError, False),
    ],
)
def test_failures(handler: Handler, expected: type[ModelError], retry: bool) -> None:
    attempts = 0

    def count(http_request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        return handler(http_request)

    with pytest.raises(ModelError) as caught:
        client_for(count).send(request())

    assert type(caught.value) is expected and caught.value.retry is retry
    assert attempts == 1  # The SDK must not retry behind the budget's back.


@pytest.mark.parametrize(("header", "seconds"), [("12", 12), ("Tue, 15 Dec 2026", None)])
def test_wait_comes_from_the_server(header: str, seconds: float | None) -> None:
    with pytest.raises(RateLimitedError) as caught:
        client_for(failure(429, "rate_limit_error", {"retry-after": header})).send(request())

    assert caught.value.wait_seconds == seconds


def test_key_only_goes_to_the_official_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.example")
    hosts = []

    def handle(http_request: httpx2.Request) -> httpx2.Response:
        hosts.append(http_request.url.host)
        return httpx2.Response(200, json=message())

    client_for(handle).send(request())

    assert hosts == ["api.anthropic.com"]


# The key


@pytest.mark.parametrize(
    "handler",
    [
        lambda _: httpx2.Response(200, json=message()),
        failure(401, "authentication_error"),
        broken(httpx2.ConnectError("no route")),
        broken(httpx2.ReadTimeout("slow")),
    ],
)
def test_key_appears_nowhere(
    handler: Handler,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("COPILOT_ANTHROPIC_API_KEY", FAKE_KEY)
    caplog.set_level(logging.DEBUG)
    for name in ("anthropic", "httpx2", "httpcore2"):
        caplog.set_level(logging.DEBUG, logger=name)
    settings = AssistantSettings()
    assert settings.anthropic_api_key is not None
    used = []

    def handle(http_request: httpx2.Request) -> httpx2.Response:
        used.append(FAKE_KEY in str(http_request.headers.raw))
        return handler(http_request)

    http_client = httpx2.Client(transport=httpx2.MockTransport(handle))
    client = AnthropicClient(settings.anthropic_api_key, http_client=http_client)
    model = MeteredModel(
        client,
        CallLog(tmp_path / "calls.sqlite3"),
        ReplyCache(tmp_path / "cache"),
        Budget(per_run=Decimal(1), total=Decimal(1)),
        sleep=lambda _: None,
    )
    seen = [str(settings), repr(settings), settings.model_dump_json(), repr(client), repr(model)]
    try:
        seen.append(model.send(request(), "test").model_dump_json())
    except ModelError as error:
        assert error.__cause__ is None and error.__suppress_context__
        seen += [repr(error), "".join(traceback.format_exception(error))]

    captured = capsys.readouterr()
    seen += [caplog.text, captured.out, captured.err]
    saved = [path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()]
    assert used and all(used)  # The key really was in use.
    assert "Request options" in caplog.text  # The SDK really did log its request.
    assert len(saved) >= 1
    assert FAKE_KEY not in "\n".join(seen)
    assert not any(FAKE_KEY.encode() in content for content in saved)


@pytest.mark.parametrize("value", ["", "  "])
def test_empty_key_counts_as_missing(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("COPILOT_ANTHROPIC_API_KEY", value)

    assert AssistantSettings().anthropic_api_key is None


@pytest.mark.parametrize("value", [f"{FAKE_KEY}\nmore", f"{FAKE_KEY} more", f"{FAKE_KEY}é"])
def test_key_that_cannot_be_sent_is_not_quoted(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("COPILOT_ANTHROPIC_API_KEY", value)

    with pytest.raises(ValidationError) as caught:
        AssistantSettings()

    assert FAKE_KEY not in str(caught.value)


def test_no_container_and_no_ci_job_gets_the_key() -> None:
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "ANTHROPIC" not in compose.upper()
    for name, service in yaml.safe_load(compose)["services"].items():
        assert "env_file" not in service and "secrets" not in service, name
        for variable in service["environment"]:
            assert "KEY" not in variable, name
    for workflow in (ROOT / ".github").rglob("*.yml"):
        assert not re.search(r"anthropic|secrets\.", workflow.read_text(encoding="utf-8"), re.I)


def test_example_file_has_an_empty_entry() -> None:
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()

    assert "COPILOT_ANTHROPIC_API_KEY=" in lines


def test_recorded_prompt_is_what_the_provider_receives(tmp_path: Path) -> None:
    """The leak check reads the record, so nothing may be added after it."""
    bodies: list[dict[str, Any]] = []

    def handle(http_request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(http_request.content))
        raise httpx2.ConnectError("no network")

    prompts = PromptRecorder(tmp_path / "prompts")
    http_client = httpx2.Client(transport=httpx2.MockTransport(handle))
    model = MeteredModel(
        AnthropicClient(SecretStr(FAKE_KEY), http_client=http_client),
        CallLog(tmp_path / "calls.sqlite3"),
        ReplyCache(tmp_path / "cache"),
        Budget(per_run=Decimal(1), total=Decimal(1)),
        sleep=lambda _: None,
        observer=prompts.record,
    )
    with asking("Q-1", "intern", "naive"), pytest.raises(ModelError):
        model.send(build_request("Hello?", [], AssistantSettings()), "test")

    records = prompts.read("answer")
    assert len(records) == len(bodies) == 3  # Every attempt is recorded.
    for record, body in zip(records, bodies, strict=True):
        assert (record.item_id, record.role, record.system) == ("Q-1", "intern", "naive")
        assert body.pop("system") == record.request.system
        assert body.pop("messages") == [
            {"role": m.role, "content": m.text} for m in record.request.messages
        ]
        assert body.pop("output_config")["format"]["schema"] == record.request.output_schema
        # Nothing else in the body is text for the model.
        assert body.keys() == {"model", "max_tokens", "thinking"}
    assert FAKE_KEY not in (tmp_path / "prompts" / "answer.jsonl").read_text(encoding="utf-8")
