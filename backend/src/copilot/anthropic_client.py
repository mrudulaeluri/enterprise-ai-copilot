"""The Anthropic API as a ModelClient, through the official SDK."""

from typing import Any

import anthropic
import httpx2
from anthropic.types import (
    MessageParam,
    OutputConfigParam,
    TextBlockParam,
    ThinkingConfigParam,
    ToolParam,
)
from pydantic import SecretStr

from copilot.model_client import (
    Message,
    ModelConnectionError,
    ModelError,
    ModelReply,
    ModelRequest,
    ModelTimeoutError,
    OverloadedError,
    ProviderFailedError,
    RateLimitedError,
    RequestRejectedError,
    SpendLimitError,
    StopReason,
    TokenUsage,
    ToolCall,
)

# Set here, because the SDK would otherwise read it from ANTHROPIC_BASE_URL and send the key
# to whatever address stands there.
BASE_URL = "https://api.anthropic.com"

_STOP_REASONS = {
    "end_turn": StopReason.COMPLETE,
    "tool_use": StopReason.TOOL_CALLS,
    "max_tokens": StopReason.CUT_OFF,
    "model_context_window_exceeded": StopReason.CUT_OFF,
    "refusal": StopReason.REFUSED,
    "schema_enforcement_failed": StopReason.SCHEMA_FAILED,
}


class AnthropicClient:
    provider = "anthropic"

    def __init__(
        self, api_key: SecretStr, timeout: float = 60, http_client: httpx2.Client | None = None
    ) -> None:
        self._client = anthropic.Anthropic(
            api_key=api_key.get_secret_value(),
            base_url=BASE_URL,
            timeout=timeout,
            # copilot.metered_model retries, so that it can check the budget each time.
            max_retries=0,
            http_client=http_client,
        )

    def send(self, request: ModelRequest) -> ModelReply:
        tools: list[ToolParam] = [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.input_schema,
            }
            for tool in request.tools
        ]
        thinking: ThinkingConfigParam = (
            {"type": "disabled"} if request.thinking == "disabled" else {"type": "adaptive"}
        )
        output_config: OutputConfigParam = {}
        if request.output_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": request.output_schema}
        if request.effort is not None:
            output_config["effort"] = request.effort
        # The current models reject temperature, top_p and top_k, so they are never sent.
        try:
            message = self._client.messages.create(
                model=request.model,
                max_tokens=request.max_output_tokens,
                system=_system(request),
                messages=[_message(message) for message in request.messages],
                tools=tools or anthropic.omit,
                tool_choice=anthropic.omit if request.may_call_tools else {"type": "none"},
                thinking=thinking,
                output_config=output_config or anthropic.omit,
            )
        except anthropic.APIError as error:
            # "from None", because the SDK's error holds the request with the key in a header.
            raise _translate(error) from None

        raw_reason: str = message.stop_reason or "missing"
        stop_reason = _STOP_REASONS.get(raw_reason, StopReason.OTHER)
        detail: str | None = raw_reason if stop_reason is StopReason.OTHER else None
        if message.stop_details is not None:
            detail = message.stop_details.category
        usage = message.usage
        return ModelReply(
            # Thinking comes in blocks of its own, before the text.
            text="".join(block.text for block in message.content if block.type == "text"),
            stop_reason=stop_reason,
            usage=TokenUsage(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_tokens=usage.cache_read_input_tokens or 0,
                cache_write_tokens=usage.cache_creation_input_tokens or 0,
            ),
            tool_calls=tuple(
                ToolCall(id=block.id, name=block.name, input=dict(block.input))
                for block in message.content
                if block.type == "tool_use"
            ),
            provider_parts=tuple(
                block.model_dump(mode="json", exclude_none=True)
                for block in message.content
                if block.type in ("thinking", "redacted_thinking")
            ),
            detail=detail,
        )


def _system(request: ModelRequest) -> str | list[TextBlockParam]:
    """The mark at the end of the system prompt covers the tools too, which come before it."""
    if not request.keep_prefix:
        return request.system
    return [{"type": "text", "text": request.system, "cache_control": {"type": "ephemeral"}}]


def _message(message: Message) -> MessageParam:
    if not (message.tool_calls or message.tool_results or message.provider_parts):
        return _as(message.role, message.text)
    parts: list[Any] = [*message.provider_parts]
    # The results have to come first, and thinking before everything else.
    parts += [
        {
            "type": "tool_result",
            "tool_use_id": result.call_id,
            "content": result.text,
            "is_error": result.is_error,
        }
        for result in message.tool_results
    ]
    if message.text:
        parts.append({"type": "text", "text": message.text})
    parts += [
        {"type": "tool_use", "id": call.id, "name": call.name, "input": call.input}
        for call in message.tool_calls
    ]
    return _as(message.role, parts)


def _as(role: str, content: Any) -> MessageParam:
    if role == "user":
        return {"role": "user", "content": content}
    return {"role": "assistant", "content": content}


def _translate(error: anthropic.APIError) -> ModelError:
    if isinstance(error, anthropic.APITimeoutError):
        return ModelTimeoutError("the model did not answer in time")
    if not isinstance(error, anthropic.APIStatusError):
        # The SDK's message can quote an invalid header, so it is not repeated.
        return ModelConnectionError("the connection to the model failed")

    message = f"{error.api_message or 'no explanation'} (HTTP {error.status_code}"
    message += f", request {error.request_id})" if error.request_id else ")"
    if isinstance(error, anthropic.EnforcedSpendLimitReachedError):
        return SpendLimitError(message)
    if isinstance(error, anthropic.RateLimitError):
        kind: type[ModelError] = RateLimitedError
    elif isinstance(error, anthropic.OverloadedError) or error.type == "overloaded_error":
        kind = OverloadedError
    elif isinstance(error, anthropic.GatewayTimeoutError) or error.type == "timeout_error":
        kind = ModelTimeoutError
    elif isinstance(error, anthropic.InternalServerError):
        kind = ProviderFailedError
    else:
        kind = RequestRejectedError
    headers = error.response.headers
    return kind(
        message,
        retry=False if headers.get("x-should-retry") == "false" else None,
        wait_seconds=_seconds(headers.get("retry-after")),
    )


def _seconds(value: str | None) -> float | None:
    try:
        return max(float(value), 0) if value else None
    except ValueError:  # The header may also hold a date.
        return None
