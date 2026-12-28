"""Stand-ins that keep the tests small and fast."""

import hashlib
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from copilot.embeddings import DIMENSION
from copilot.sources import SourceDocument, SourceMessage

START = datetime(2026, 3, 2, 14, 0, tzinfo=UTC)


class FakeEmbedder:
    """Texts that share words get similar vectors. A token is a word."""

    def __init__(self, max_tokens: int = 40, model: str = "fake@1") -> None:
        self.max_tokens = max_tokens
        self.model = model
        self.embedded: list[str] = []

    def count_tokens(self, text: str) -> int:
        return len(text.split())

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.embedded += texts
        return [self._vector(text) for text in texts]

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * DIMENSION
        for word in re.findall(r"\w+", text.casefold()):
            vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % DIMENSION] += 1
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


def document(external_id: str, text: str, title: str = "Yard rules") -> SourceDocument:
    return SourceDocument(
        external_id=external_id,
        title=title,
        container="Operations/Guides",
        author="Ada Example",
        created_at=START,
        updated_at=START,
        status="active",
        text=text,
    )


def message(
    minutes: float, text: str, thread: float | None = None, channel: str = "C1", by: str = "Ada"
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
        channel_id=channel,
        ts=f"{sent_at.timestamp():.6f}",
        thread_ts=None
        if thread is None
        else f"{(START + timedelta(minutes=thread)).timestamp():.6f}",
    )
