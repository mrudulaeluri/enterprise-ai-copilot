"""What the assistant needs from a language model, whichever provider serves it.

copilot.anthropic_client implements ModelClient for the Anthropic API. Another provider,
such as Amazon Bedrock, can be added as a second implementation.

A model that replies always gives a ModelReply, and its stop reason says whether the text can
be used. A call without a reply raises one of the errors below.
"""

from enum import StrEnum
from typing import Any, ClassVar, Literal, Protocol

from pydantic import BaseModel, ConfigDict

type Thinking = Literal["disabled", "adaptive"]
type Effort = Literal["low", "medium", "high", "xhigh", "max"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Message(_Frozen):
    role: Literal["user", "assistant"]
    text: str


class ModelRequest(_Frozen):
    """Everything that decides the reply. The cache key covers all of it."""

    model: str
    thinking: Thinking
    # How much work the model puts into the reply. None means the default of the model.
    effort: Effort | None = None
    # Thinking counts toward this limit too.
    max_output_tokens: int
    system: str
    messages: tuple[Message, ...]
    # A JSON schema that the reply has to follow.
    output_schema: dict[str, Any] | None = None


class TokenUsage(_Frozen):
    """The four kinds of tokens are billed separately, and no token is counted twice."""

    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


class StopReason(StrEnum):
    COMPLETE = "complete"
    CUT_OFF = "cut_off"  # by the token limit
    REFUSED = "refused"
    SCHEMA_FAILED = "schema_failed"  # the provider could not make the reply follow the schema
    OTHER = "other"


class ModelReply(_Frozen):
    text: str
    stop_reason: StopReason
    usage: TokenUsage
    # The category of a refusal, or the provider's own name for another stop reason.
    detail: str | None = None


class ModelClient(Protocol):
    @property
    def provider(self) -> str: ...

    def send(self, request: ModelRequest) -> ModelReply:
        """Make one attempt. Retries belong to copilot.metered_model, which counts the cost."""
        ...


class ModelError(RuntimeError):
    """The call gave no reply."""

    outcome: ClassVar[str] = "failed"
    worth_retrying: ClassVar[bool] = False
    # The provider may have done the work and charge for it, although no reply arrived.
    may_be_billed: ClassVar[bool] = False

    def __init__(
        self, message: str, *, retry: bool | None = None, wait_seconds: float | None = None
    ) -> None:
        super().__init__(message)
        self.retry = self.worth_retrying if retry is None else retry
        self.wait_seconds = wait_seconds


class ModelTimeoutError(ModelError):
    outcome = "timeout"
    worth_retrying = True
    may_be_billed = True


class ModelConnectionError(ModelError):
    outcome = "connection_failed"
    worth_retrying = True
    may_be_billed = True


class RateLimitedError(ModelError):
    outcome = "rate_limited"
    worth_retrying = True


class OverloadedError(ModelError):
    outcome = "overloaded"
    worth_retrying = True


class ProviderFailedError(ModelError):
    """An internal error of the provider."""

    outcome = "provider_failed"
    worth_retrying = True


class SpendLimitError(ModelError):
    """The account has reached its limit at the provider. Waiting a few seconds is no help."""

    outcome = "spend_limit"


class RequestRejectedError(ModelError):
    """The provider did not accept the request, the key or the model."""

    outcome = "rejected"
