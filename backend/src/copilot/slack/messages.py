"""Turns a message of Slack into one for the index: its own text, its author and its time.

Only the text field counts. Previews, forwarded messages, attachments, files and blocks can carry
the text of a private channel into a public one, so copilot.slack.api does not even read them.
"""

import re
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any, Final

from copilot.slack.api import Posted
from copilot.sources import SourceMessage

# The metadata that make slack-seed adds. It holds our ID, the original time and the author.
EVENT_TYPE: Final = "larkfield_message"
MESSAGE_ID, SENT_AT, AUTHOR = "message_id", "sent_at", "author"

# The kinds of message that somebody has written. All others are notes of Slack itself, for
# example that somebody has joined, or the place of a deleted message.
_WRITTEN = {"", "bot_message", "file_share", "me_message", "thread_broadcast"}

_SPECIAL = re.compile(r"<([^<>]+)>")

# Finds the name of a user by the ID.
type UserName = Callable[[str], str]


def is_written(message: Posted) -> bool:
    return message.subtype in _WRITTEN and bool(message.text.strip())


def in_thread(message: Posted) -> bool:
    """A first message whose replies are all gone is an ordinary one again."""
    return message.is_reply or message.reply_count > 0


def own_text(raw: str, user_name: UserName) -> str:
    """The text as it was typed. Slack marks up links and names, and escapes three characters."""

    def undo(match: re.Match[str]) -> str:
        target, _, label = match[1].partition("|")
        if target.startswith("@"):
            return f"@{label or user_name(target[1:]) or 'somebody'}"
        if target.startswith("#"):
            return f"#{label or 'a-channel'}"
        if target.startswith("!"):
            return label or f"@{target[1:].partition('^')[0]}"
        address = re.sub(r"^(?:https?://|mailto:|tel:)", "", target).rstrip("/")
        if not label:
            return target
        return label if label.rstrip("/") in (target, address) else f"{label} ({target})"

    text = _SPECIAL.sub(undo, raw)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def escape(text: str) -> str:
    """The three characters that Slack would read as markup."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def as_source_messages(
    messages: Iterable[Posted],
    *,
    channel_id: str,
    channel_name: str,
    label: str | None,
    seeder_bot: str,
    user_name: UserName,
) -> list[SourceMessage]:
    """Everything that somebody has written, with the label of the channel."""
    result = []
    for message in messages:
        if not is_written(message):
            continue
        original = _original(message, seeder_bot)
        sent_at = original[0] if original else _moment(message.ts)
        author = original[1] if original else (user_name(message.user) or "Unknown")
        root = message.thread_ts if message.is_reply else message.ts
        result.append(
            SourceMessage(
                external_id=f"{channel_id}:{message.ts}",
                title=f"#{channel_name}",
                container=f"#{channel_name}",
                author=author,
                created_at=sent_at,
                updated_at=_moment(message.edited) if message.edited else sent_at,
                status="active",
                text=own_text(message.text, user_name),
                label=label,
                channel_id=channel_id,
                ts=message.ts,
                thread_ts=root if in_thread(message) else None,
            )
        )
    return result


def message_metadata(message_id: str, sent_at: str, author: str) -> dict[str, Any]:
    """What Slack gets to know about a message of ours. Never add a label or a recorded fact."""
    payload = {MESSAGE_ID: message_id, SENT_AT: sent_at, AUTHOR: author}
    return {"event_type": EVENT_TYPE, "event_payload": payload}


def message_id(message: Posted, seeder_bot: str) -> str | None:
    """Our own ID, if the seeder has posted the message. Anybody else could make one up."""
    payload = _payload(message, seeder_bot)
    value = payload.get(MESSAGE_ID)
    return value if isinstance(value, str) and value else None


def _original(message: Posted, seeder_bot: str) -> tuple[datetime, str] | None:
    payload = _payload(message, seeder_bot)
    sent_at, author = payload.get(SENT_AT), payload.get(AUTHOR)
    if not isinstance(sent_at, str) or not isinstance(author, str) or not author:
        return None
    try:
        return _moment(sent_at), author
    except (ValueError, OverflowError, OSError):
        return None


def _payload(message: Posted, seeder_bot: str) -> Mapping[str, Any]:
    if not seeder_bot or message.bot_id != seeder_bot:
        return {}
    if message.metadata.get("event_type") != EVENT_TYPE:
        return {}
    payload = message.metadata.get("event_payload")
    return payload if isinstance(payload, dict) else {}


def _moment(ts: str) -> datetime:
    return datetime.fromtimestamp(float(ts), UTC)
