"""Larkfield's Slack channels and messages.

Every channel is a YAML file with its members, the conversations that matter, and
everyday talk that is repeated with other people, words and dates. to_slack_export
gives the result in the shape of Slack's own API, so that the real connector can take
the place of this module later.
"""

import random
from collections import defaultdict
from collections.abc import Iterator, Mapping
from datetime import date, datetime, timedelta, timezone
from importlib.resources.abc import Traversable
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from copilot.strict_yaml import parse_yaml
from larkfield.company import CompanyData, data_directory
from larkfield.content import Channel, ContentError, Message, Renderer, fill_slots

FIRST_DAY = date(2026, 1, 5)
MAXIMUM_USES = 3
_EASTERN = timezone(timedelta(hours=-5))

type Text = Annotated[str, Field(min_length=1)]
type _Words = Mapping[str, tuple[Text, ...]]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Line(_Model):
    by: Text
    text: Text
    hints_at_private: bool = False


class _Thread(_Model):
    at: datetime
    messages: Annotated[tuple[_Line, ...], Field(min_length=2)]


class _Script(_Model):
    messages: Annotated[tuple[_Line, ...], Field(min_length=2)]
    # Who can play a role. Any member can play the others.
    roles: Mapping[str, tuple[Text, ...]] = {}


class _Single(_Model):
    text: Text
    # The months in which the message makes sense, for example if it mentions snow.
    months: tuple[int, ...] = ()


class _ChannelFile(_Model):
    id: Annotated[str, Field(pattern=r"^CLF\d{3}$")]
    name: Text
    label: Text
    private: bool
    topic: Text
    members: Annotated[tuple[Text, ...], Field(min_length=2)]
    threads: tuple[_Thread, ...]
    script_threads: int
    scripts: tuple[_Script, ...]
    single_messages: int
    single_authors: tuple[Text, ...] = ()
    singles: tuple[_Single, ...]


def load_slack(
    data: CompanyData, directory: Traversable | None = None
) -> tuple[tuple[Channel, ...], tuple[Message, ...]]:
    """All channels in the order of their IDs, and all messages in the order of time."""
    root = directory or data_directory()
    words = {
        name: tuple(values) for name, values in _mapping(root.joinpath("slack_words.yaml")).items()
    }
    files = [
        _ChannelFile.model_validate(_mapping(path)) for path in root.joinpath("slack").iterdir()
    ]
    files.sort(key=lambda file: file.id)
    writer = _Writer(Renderer(data), words, data.company.as_of)
    messages = [message for file in files for message in writer.messages(file)]
    channels = tuple(
        Channel(file.id, file.name, file.label, file.private, file.topic, file.members)
        for file in files
    )
    return channels, tuple(sorted(messages, key=lambda message: message.ts))


def _mapping(path: Traversable) -> dict[str, Any]:
    content = parse_yaml(path.read_text(encoding="utf-8"))
    if not isinstance(content, dict):
        raise ContentError(f"{path.name}: expected a mapping")
    return content


class _Writer:
    def __init__(self, renderer: Renderer, words: _Words, as_of: date) -> None:
        self._renderer = renderer
        self._words = words
        self._as_of = as_of
        self._timestamps: set[str] = set()

    def messages(self, file: _ChannelFile) -> Iterator[Message]:
        rng = random.Random(file.id)  # noqa: S311 (repeatable text, not security)
        for thread in file.threads:
            yield from self._thread(file.id, thread.at, thread.messages, {}, rng)

        for script, use in _spread(file.scripts, file.script_threads, rng):
            cast = _cast(script, file.members, rng)
            lines = [line.model_copy(update={"by": cast[line.by]}) for line in script.messages]
            # Within a thread, a slot always stands for the same word.
            words = {name: rng.choice(choices) for name, choices in self._words.items()}
            yield from self._thread(file.id, self._moment(use, rng), lines, words, rng)

        for single, use in _spread(file.singles, file.single_messages, rng):
            author = rng.choice(file.single_authors or file.members)
            line = _Line(by=author, text=fill_slots(single.text, {}, self._words, rng))
            moment = self._moment(use, rng, single.months)
            yield self._message(file.id, moment, line, None, rng)

    def _moment(self, use: int, rng: random.Random, months: tuple[int, ...] = ()) -> datetime:
        """A random moment during working hours on a weekday.

        The year is divided into one part per use, so that a text comes back only after
        a while. A text that belongs to certain months stays in those months instead.
        """
        days = (self._as_of - FIRST_DAY).days + 1
        part = days // MAXIMUM_USES
        while True:
            offset = rng.randrange(days) if months else use * part + rng.randrange(part)
            day = FIRST_DAY + timedelta(days=offset)
            if day.weekday() < 5 and (not months or day.month in months):
                break
        start = datetime(day.year, day.month, day.day, 7, 30, tzinfo=_EASTERN)
        return start + timedelta(minutes=rng.randint(0, 540))

    def _thread(
        self,
        channel_id: str,
        start: datetime,
        lines: tuple[_Line, ...] | list[_Line],
        words: Mapping[str, str],
        rng: random.Random,
    ) -> Iterator[Message]:
        moment = start.replace(tzinfo=_EASTERN)
        parent: str | None = None
        for line in lines:
            line = line.model_copy(update={"text": fill_slots(line.text, words, {}, rng)})
            message = self._message(channel_id, moment, line, parent, rng, in_thread=True)
            parent = message.thread_ts
            yield message
            moment += timedelta(minutes=rng.randint(1, 9))

    def _message(
        self,
        channel_id: str,
        moment: datetime,
        line: _Line,
        parent: str | None,
        rng: random.Random,
        *,
        in_thread: bool = False,
    ) -> Message:
        moment = moment.replace(second=rng.randint(0, 59))
        ts = f"{int(moment.timestamp())}.{rng.randint(0, 999999):06}"
        if ts in self._timestamps:
            raise ContentError(f"the timestamp {ts} is used twice")
        self._timestamps.add(ts)
        return Message(
            channel_id=channel_id,
            author=line.by,
            sent_at=moment,
            ts=ts,
            thread_ts=(parent or ts) if in_thread else None,
            content=self._renderer.render(line.text, moment.date()),
            hints_at_private=line.hints_at_private,
        )


def _spread[T](items: tuple[T, ...], count: int, rng: random.Random) -> list[tuple[T, int]]:
    """Take count items, each with the number of times that it was used before.

    Nothing is used again before everything else was used.
    """
    if count > MAXIMUM_USES * len(items):
        raise ContentError(f"{len(items)} texts are too few for {count} uses")
    chosen: list[tuple[T, int]] = []
    for use in range(MAXIMUM_USES):
        batch = rng.sample(items, min(len(items), count - len(chosen)))
        chosen += [(item, use) for item in batch]
    return chosen


def _cast(script: _Script, members: tuple[str, ...], rng: random.Random) -> dict[str, str]:
    """A different member for each role, starting with the roles that few can play."""
    roles = sorted(
        {line.by for line in script.messages}, key=lambda role: (role not in script.roles, role)
    )
    cast: dict[str, str] = {}
    for role in roles:
        free = [name for name in script.roles.get(role, members) if name not in cast.values()]
        if not free:
            raise ContentError(f"nobody is left for the role {role}")
        cast[role] = rng.choice(free)
    return cast


def to_slack_export(
    data: CompanyData, channels: tuple[Channel, ...], messages: tuple[Message, ...]
) -> dict[str, Any]:
    """Users, channels and messages with the field names of Slack's API.

    The label of a channel and the facts of a message are not part of Slack. They are
    kept in label and in Slack's metadata field, where a connector can ignore them.
    """
    users = {employee.name: f"ULF{n:03}" for n, employee in enumerate(data.company.employees, 1)}
    replies: dict[str, list[Message]] = defaultdict(list)
    for message in messages:
        if message.is_reply and message.thread_ts:
            replies[message.thread_ts].append(message)

    def as_json(message: Message) -> dict[str, Any]:
        result: dict[str, Any] = {
            "type": "message",
            "channel": message.channel_id,
            "user": users[message.author],
            "text": message.content.text,
            "ts": message.ts,
        }
        if message.thread_ts:
            result["thread_ts"] = message.thread_ts
        if message.ts in replies:
            answers = replies[message.ts]
            result["reply_count"] = len(answers)
            result["reply_users"] = sorted({users[answer.author] for answer in answers})
            result["latest_reply"] = answers[-1].ts
        if message.content.facts or message.hints_at_private:
            result["metadata"] = {
                "event_type": "larkfield_content",
                "event_payload": {
                    "facts": [
                        {"id": fact.fact_id, "state": fact.state} for fact in message.content.facts
                    ],
                    "hints_at_private": message.hints_at_private,
                },
            }
        return result

    return {
        "users": [
            {
                "id": users[employee.name],
                "name": employee.email.partition("@")[0],
                "real_name": employee.name,
                "profile": {"title": employee.title, "email": employee.email},
            }
            for employee in data.company.employees
        ],
        "channels": [
            {
                "id": channel.id,
                "name": channel.name,
                "is_channel": True,
                "is_private": channel.is_private,
                "topic": {"value": channel.topic},
                "members": [users[name] for name in channel.members],
                "num_members": len(channel.members),
                "label": channel.label,
            }
            for channel in channels
        ],
        "messages": [as_json(message) for message in messages],
    }
