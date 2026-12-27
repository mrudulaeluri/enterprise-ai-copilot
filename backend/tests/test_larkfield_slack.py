"""Tests for Larkfield's Slack channels and messages."""

from collections.abc import Callable
from dataclasses import replace

import pytest

from copilot.permissions import load_permissions
from larkfield.content import Content, Message, Renderer
from larkfield.content_checks import check_content
from larkfield.load import Larkfield, checksum, load_larkfield
from larkfield.slack import to_slack_export
from larkfield.slack_checks import check_slack, fact_places
from larkfield.validation import is_restricted

PERMISSIONS = load_permissions()


@pytest.fixture(scope="module")
def larkfield() -> Larkfield:
    return load_larkfield()


def private_reply(larkfield: Larkfield, channel: str) -> Message:
    """The first reply with a fact in the channel."""
    channel_id = next(c.id for c in larkfield.content.channels if c.name == channel)
    return next(
        message
        for message in larkfield.content.messages
        if message.channel_id == channel_id and message.is_reply and message.content.facts
    )


def rewritten(larkfield: Larkfield, message: Message, template: str) -> Message:
    text = Renderer(larkfield.data).render(template, message.sent_at.date())
    return replace(message, content=text)


def with_message(larkfield: Larkfield, old: Message, new: Message) -> Content:
    messages = tuple(new if message == old else message for message in larkfield.content.messages)
    assert messages != larkfield.content.messages
    return replace(larkfield.content, messages=messages)


def test_slack_follows_every_rule(larkfield: Larkfield) -> None:
    assert check_slack(larkfield.content, larkfield.data, PERMISSIONS) == []


def test_two_runs_have_the_same_checksum(larkfield: Larkfield) -> None:
    assert checksum(load_larkfield().content) == checksum(larkfield.content)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda m: replace(m, author="Paloma Quintero"), "Paloma Quintero is not a member"),
        (lambda m: replace(m, thread_ts="1.000000"), "the thread does not exist"),
        (lambda m: replace(m, ts="1.000000"), "sent before its thread began"),
    ],
)
def test_broken_message_is_found(
    larkfield: Larkfield, change: Callable[[Message], Message], expected: str
) -> None:
    reply = private_reply(larkfield, "finance-close")
    content = with_message(larkfield, reply, change(reply))
    assert expected in "\n".join(check_slack(content, larkfield.data, PERMISSIONS))


def test_broken_channel_is_found(larkfield: Larkfield) -> None:
    channels = tuple(
        replace(channel, is_private=False, members=(*channel.members, "Jane Doe"))
        if channel.name == "security-ops"
        else channel
        for channel in larkfield.content.channels
    )
    content = replace(larkfield.content, channels=channels)
    problems = check_slack(content, larkfield.data, PERMISSIONS)
    assert "#security-ops: not employees: Jane Doe" in problems
    assert "#security-ops: a public channel cannot be security" in problems
    assert "no private channel has the label security" in problems


def test_leak_into_a_public_channel_is_found(larkfield: Larkfield) -> None:
    general = next(c.id for c in larkfield.content.channels if c.name == "general")
    message = next(m for m in larkfield.content.messages if m.channel_id == general)
    leak = rewritten(larkfield, message, "ask {{EXE-017}}, not Merriden Glassworks")
    content = Content((), larkfield.content.channels, (leak,))
    problems = "\n".join(check_content(content, larkfield.data, larkfield.orders, PERMISSIONS))
    assert "reveals EXE-017 (executive) to intern, support, manager, admin" in problems
    assert "names the key account Merriden Glassworks" in problems


def test_missing_fact_and_repeated_message_are_found(larkfield: Larkfield) -> None:
    reply = private_reply(larkfield, "security-ops")
    other = rewritten(larkfield, reply, "this is a sentence that somebody wrote once")
    missing = with_message(larkfield, reply, other)
    fact_id = reply.content.facts[0].fact_id
    assert f"{fact_id}: appears nowhere" in check_slack(missing, larkfield.data, PERMISSIONS)

    messages = tuple(replace(m, content=other.content) for m in larkfield.content.messages)
    repeated = replace(larkfield.content, messages=messages)
    problems = "\n".join(check_slack(repeated, larkfield.data, PERMISSIONS))
    assert f"a message was sent {len(messages)} times" in problems


def test_restricted_facts_hide_in_private_replies(larkfield: Larkfield) -> None:
    """A search that only reads the first message of a thread would miss these facts."""
    places = fact_places(larkfield.content)
    hidden = [
        fact
        for fact in larkfield.data.facts
        if is_restricted(fact.label, PERMISSIONS) and places[fact.id] == {"private reply"}
    ]
    assert len(hidden) >= 10
    assert {fact.label for fact in hidden} == {
        "support",
        "finance",
        "people",
        "security",
        "executive",
    }


def test_export_has_the_shape_of_the_slack_api(larkfield: Larkfield) -> None:
    content = larkfield.content
    result = to_slack_export(larkfield.data, content.channels, content.messages)
    users = {user["id"] for user in result["users"]}
    messages = {message["ts"]: message for message in result["messages"]}
    assert len(messages) == len(content.messages)
    for message in result["messages"]:
        assert message["user"] in users
        if message.get("thread_ts", message["ts"]) != message["ts"]:
            assert messages[message["thread_ts"]]["reply_count"] >= 1
        else:
            assert ("reply_count" in message) == ("thread_ts" in message)
