"""Where knowledge comes from: a small interface that every connector implements.

Ingest only knows this interface. Today a reader for exported files implements it, and
connectors for Google Drive and Slack will do the same.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

type Status = Literal["active", "superseded"]


@dataclass(frozen=True, slots=True, kw_only=True)
class SourceItem:
    """What documents and Slack messages have in common."""

    external_id: str
    title: str
    # The folder of a document, or the channel of a message.
    container: str
    author: str
    created_at: datetime
    updated_at: datetime
    status: Status
    text: str
    # The access label, as the source reports its sharing settings. None if it reports none.
    label: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class SourceDocument(SourceItem):
    """A document, with its text as Markdown."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SourceMessage(SourceItem):
    channel_id: str
    # Slack's timestamp, which identifies the message within its channel.
    ts: str
    # The ts of the first message of the thread. The first message carries its own.
    thread_ts: str | None


class Source(Protocol):
    def documents(self) -> Iterable[SourceDocument]: ...

    def messages(self) -> Iterable[SourceMessage]: ...
