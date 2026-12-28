"""Reads documents and Slack messages from a folder of exported files.

    documents/*.md         Markdown with the metadata as front matter
    slack/users.json       users, channels and messages with the field names of Slack
    slack/channels.json
    slack/messages.json

A field that is not listed here stops the ingest. An export that carries access labels or
other notes about its content can therefore never slip into the search index.
"""

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from copilot.sources import SourceDocument, SourceMessage, Status
from copilot.strict_yaml import parse_yaml

type _Text = Annotated[str, Field(min_length=1)]


class SourceError(ValueError):
    """The exported files are missing, or they contradict each other."""


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _FrontMatter(_Record):
    id: _Text
    title: _Text
    folder: _Text
    author: _Text
    created: date
    updated: date
    status: Status


class _Profile(_Record):
    title: str
    email: str


class _User(_Record):
    id: _Text
    name: str
    real_name: _Text
    profile: _Profile


class _Topic(_Record):
    value: str


class _Channel(_Record):
    id: _Text
    name: _Text
    is_channel: bool
    is_private: bool
    topic: _Topic
    members: tuple[str, ...]
    num_members: int


class _Message(_Record):
    type: Literal["message"]
    channel: _Text
    user: _Text
    text: _Text
    ts: _Text
    thread_ts: str | None = None
    reply_count: int = 0
    reply_users: tuple[str, ...] = ()
    latest_reply: str | None = None


class ExportedFiles:
    """A source that reads one export folder."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        for part in ("documents", "slack"):
            if not (folder / part).is_dir():
                raise SourceError(f"{folder} has no folder named {part}")

    def documents(self) -> Iterator[SourceDocument]:
        for path in sorted((self._folder / "documents").rglob("*.md")):
            head, text = _split_front_matter(path)
            yield SourceDocument(
                external_id=head.id,
                title=head.title,
                container=head.folder,
                author=head.author,
                created_at=datetime.combine(head.created, time(), UTC),
                updated_at=datetime.combine(head.updated, time(), UTC),
                status=head.status,
                text=text,
            )

    def messages(self) -> Iterator[SourceMessage]:
        users = {user.id: user.real_name for user in self._read("users", _User)}
        channels = {channel.id: channel.name for channel in self._read("channels", _Channel)}
        for message in self._read("messages", _Message):
            if message.user not in users or message.channel not in channels:
                raise SourceError(f"message {message.ts} has an unknown user or channel")
            sent_at = datetime.fromtimestamp(float(message.ts), UTC)
            channel = f"#{channels[message.channel]}"
            yield SourceMessage(
                external_id=f"{message.channel}:{message.ts}",
                title=channel,
                container=channel,
                author=users[message.user],
                created_at=sent_at,
                updated_at=sent_at,
                status="active",
                text=message.text,
                channel_id=message.channel,
                ts=message.ts,
                thread_ts=message.thread_ts,
            )

    def _read[T: _Record](self, name: str, record: type[T]) -> list[T]:
        items = json.loads((self._folder / "slack" / f"{name}.json").read_text(encoding="utf-8"))
        return TypeAdapter(list[record]).validate_python(items)  # type: ignore[valid-type]


def _split_front_matter(path: Path) -> tuple[_FrontMatter, str]:
    parts = path.read_text(encoding="utf-8").split("---\n", 2)
    if len(parts) != 3 or parts[0]:
        raise SourceError(f"{path.name} does not start with front matter")
    return _FrontMatter.model_validate(parse_yaml(parts[1])), parts[2].strip()
