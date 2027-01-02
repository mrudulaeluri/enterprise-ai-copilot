"""Stand-ins that keep the tests small and fast."""

import hashlib
import json
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from copilot.embeddings import DIMENSION
from copilot.model_client import (
    Message,
    ModelReply,
    ModelRequest,
    StopReason,
    TokenUsage,
    ToolCall,
)
from copilot.sources import SourceDocument, SourceMessage

START = datetime(2026, 3, 2, 14, 0, tzinfo=UTC)


class FakeEmbedder:
    """Texts that share words get similar vectors. A token is a word."""

    def __init__(
        self, max_tokens: int = 40, model: str = "fake@1", dimension: int = DIMENSION
    ) -> None:
        self.dimension = dimension
        self.max_tokens = max_tokens
        self.model = model
        self.embedded: list[str] = []

    def count_tokens(self, text: str) -> int:
        return len(text.split())

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.embedded += texts
        return [self._vector(text) for text in texts]

    def embed_question(self, question: str) -> list[float]:
        return self.embed([question])[0]

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        for word in re.findall(r"\w+", text.casefold()):
            vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % self.dimension] += 1
        length = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / length for value in vector]


@dataclass
class FakeSource:
    files: list[SourceDocument] = field(default_factory=list)
    chat: list[SourceMessage] = field(default_factory=list)

    def documents(self) -> Iterable[SourceDocument]:
        return self.files

    def messages(self) -> Iterable[SourceMessage]:
        return self.chat


def document(
    external_id: str, text: str, title: str = "Yard rules", label: str | None = "general"
) -> SourceDocument:
    return SourceDocument(
        external_id=external_id,
        title=title,
        container="Operations/Guides",
        author="Ada Example",
        created_at=START,
        updated_at=START,
        status="active",
        text=text,
        label=label,
    )


def message(
    minutes: float,
    text: str,
    thread: float | None = None,
    channel: str = "C1",
    by: str = "Ada",
    label: str | None = "general",
) -> SourceMessage:
    """A message sent some minutes after START, in a thread that began at another minute."""
    sent_at = START + timedelta(minutes=minutes)
    return SourceMessage(
        external_id=f"{channel}:{sent_at.timestamp():.6f}",
        title=f"#{channel}",
        container=f"#{channel}",
        author=by,
        created_at=sent_at,
        updated_at=sent_at,
        status="active",
        text=text,
        label=label,
        channel_id=channel,
        ts=f"{sent_at.timestamp():.6f}",
        thread_ts=None
        if thread is None
        else f"{(START + timedelta(minutes=thread)).timestamp():.6f}",
    )


def request(text: str = "Hello", model: str = "claude-haiku-5-5") -> ModelRequest:
    return ModelRequest(
        model=model,
        thinking="disabled",
        max_output_tokens=1000,
        system="Be brief.",
        messages=(Message(role="user", text=text),),
    )


def reply(text: str = "Hi", stop_reason: StopReason = StopReason.COMPLETE) -> ModelReply:
    usage = TokenUsage(input_tokens=1000, output_tokens=100)
    return ModelReply(text=text, stop_reason=stop_reason, usage=usage)


class FakeModel:
    """Gives the prepared replies one after the other, and raises those that are errors."""

    provider = "fake"

    def __init__(self, *replies: ModelReply | BaseException) -> None:
        self.replies = list(replies)
        self.requests: list[ModelRequest] = []

    def send(self, request: ModelRequest) -> ModelReply:
        self.requests.append(request)
        result = self.replies.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def calls(*wanted: ToolCall, text: str = "") -> ModelReply:
    """A reply that asks for tools."""
    return reply(text, StopReason.TOOL_CALLS).model_copy(update={"tool_calls": wanted})


def final(*claims: tuple[str, list[int]], can_answer: bool = True) -> ModelReply:
    """A reply in the form of copilot.answers."""
    drafted = [{"text": text, "sources": sources} for text, sources in claims]
    return reply(json.dumps({"can_answer": can_answer, "claims": drafted}))


def answered(
    *claims: tuple[str, list[int]],
    can_answer: bool = True,
    others: Sequence[tuple[int, int, str]] = (),
) -> ModelReply:
    """A reply in the form of the agent. others has a claim, a source and its other value."""
    drafted = [{"text": text, "sources": sources} for text, sources in claims]
    values = [{"claim": c, "source": s, "value": v} for c, s, v in others]
    fields = {"can_answer": can_answer, "claims": drafted, "other_values": values}
    return reply(json.dumps(fields))
