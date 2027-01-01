"""Compare the conversations in Slack with the originals, chunk by chunk.

Run with: make slack-compare

It reads Slack as the reader does. The report names every difference and contains text of the
messages, so it is written to a file and never to a log.
"""

import difflib
import logging
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from copilot.chunking import Conversation, CountTokens, chunk_conversation, group_messages
from copilot.config import SlackSettings
from copilot.drive.source import http_client
from copilot.drive.tokens import SignInError
from copilot.embeddings import E5Embedder
from copilot.ingest import conversation_entry
from copilot.log_ids import log_without_ids
from copilot.slack.api import SlackError
from copilot.slack.channels import ChannelError
from copilot.slack.source import SlackSource, open_reader
from copilot.sources import SourceMessage
from larkfield.content import Content
from larkfield.load import load_larkfield

_METADATA = ("kind", "title", "container", "authors", "created_at", "updated_at", "status", "label")

# The channel, whether it is a thread, and when it was first written.
type _Key = tuple[str, bool, datetime]


@dataclass(slots=True)
class Comparison:
    messages: int = 0
    equal_messages: int = 0
    conversations: int = 0
    equal_conversations: int = 0
    chunks: int = 0
    equal_chunks: int = 0
    differences: list[str] = field(default_factory=list)


def originals(content: Content) -> list[SourceMessage]:
    channels = {channel.id: channel for channel in content.channels}
    return [
        SourceMessage(
            external_id=f"{message.channel_id}:{message.ts}",
            title=f"#{channels[message.channel_id].name}",
            container=f"#{channels[message.channel_id].name}",
            author=message.author,
            created_at=datetime.fromtimestamp(float(message.ts), UTC),
            updated_at=datetime.fromtimestamp(float(message.ts), UTC),
            status="active",
            text=message.content.text,
            label=channels[message.channel_id].label,
            channel_id=message.channel_id,
            ts=message.ts,
            thread_ts=message.thread_ts,
        )
        for message in content.messages
    ]


def compare(
    content: Content,
    found: Iterable[SourceMessage],
    count_tokens: CountTokens,
    max_tokens: int,
) -> Comparison:
    result = Comparison()
    in_slack = list(found)
    expected, actual = _by_key(originals(content)), _by_key(in_slack)
    shown = {_fingerprint(message) for message in in_slack}
    result.messages = len(content.messages)
    result.equal_messages = sum(_fingerprint(m) in shown for m in originals(content))
    for key, conversation in expected.items():
        result.conversations += 1
        name = f"{key[0]} {'thread' if key[1] else 'day'} of {key[2]:%Y-%m-%d %H:%M:%S}"
        chunks = [
            (c.heading, c.text) for c in chunk_conversation(conversation, count_tokens, max_tokens)
        ]
        result.chunks += len(chunks)
        other = actual.pop(key, None)
        if other is None:
            result.differences.append(f"{name}: not in Slack")
            continue
        notes = []
        ours = conversation_entry(conversation, conversation.messages[0].label or "")
        theirs = conversation_entry(other, other.messages[0].label or "")
        for field_name in _METADATA:
            mine, its = getattr(ours, field_name), getattr(theirs, field_name)
            if mine != its:
                notes.append(f"{name}: {field_name} is {its}, not {mine}")
        other_chunks = [
            (c.heading, c.text) for c in chunk_conversation(other, count_tokens, max_tokens)
        ]
        result.equal_chunks += sum(chunk in other_chunks for chunk in chunks)
        if chunks != other_chunks:
            before, after = ("\n".join(f"{h}\n{t}" for h, t in c) for c in (chunks, other_chunks))
            lines = difflib.unified_diff(
                before.splitlines(), after.splitlines(), "original", "slack", "", "", 0
            )
            notes.append("\n".join([f"{name}: the text differs", *lines]))
        result.equal_conversations += not notes
        result.differences += notes
    result.differences += [
        f"{key[0]} {'thread' if key[1] else 'day'} of {key[2]}: only in Slack" for key in actual
    ]
    return result


def _by_key(messages: Iterable[SourceMessage]) -> dict[_Key, Conversation]:
    """Two messages of one channel never have the same time, down to the microsecond."""
    return {
        (c.messages[0].title, c.is_thread, c.messages[0].created_at): c
        for c in group_messages(messages)
    }


def _fingerprint(message: SourceMessage) -> tuple[str, str, datetime, str, bool]:
    in_thread = message.thread_ts is not None
    return message.title, message.author, message.created_at, message.text, in_thread


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python -m larkfield.slack_compare <report file>")
        return 2
    log_without_ids(logging.WARNING, "%(levelname)s %(message)s")
    embedder = E5Embedder()
    try:
        with http_client() as http:
            source = SlackSource(*open_reader(SlackSettings(), http), lambda: time.sleep(1.1))
            result = compare(
                load_larkfield().content,
                source.messages(),
                embedder.count_tokens,
                embedder.max_tokens,
            )
    except (ChannelError, SignInError, SlackError) as error:
        print(f"Stopped: {error}")
        return 1
    report = Path(sys.argv[1])
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("\n\n".join(result.differences) + "\n", encoding="utf-8")
    print(f"{result.equal_messages} of {result.messages} messages are identical")
    print(f"{result.equal_conversations} of {result.conversations} conversations are identical")
    print(f"{result.equal_chunks} of {result.chunks} chunks are equal")
    print(f"{len(result.differences)} differences in {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
