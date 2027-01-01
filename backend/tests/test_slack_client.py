"""Tests for the Slack client, the label of a channel, the text of a message and the socket."""

import json
import logging
import stat
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fake_slack import (
    APP_TOKEN,
    PERSON,
    RATE_LIMIT,
    READER,
    SECRET_ADDRESS,
    SEEDER,
    TEAM,
    Answer,
    FakeSlack,
    FakeSocket,
    refused,
)

from copilot.config import SlackSettings
from copilot.slack.api import ChannelInfo, Slack, SlackError
from copilot.slack.channels import (
    ChannelError,
    SavedChannel,
    SavedChannels,
    find_access,
    load_channels,
    save_channels,
)
from copilot.slack.messages import (
    Names,
    as_source_messages,
    escape,
    message_metadata,
    own_text,
)
from copilot.slack.socket import Feed, Received, Socket
from copilot.slack.source import SlackSource, open_reader

GATE = "CGATE"


@pytest.fixture
def fake() -> FakeSlack:
    fake = FakeSlack()
    fake.add_channel(GATE, "gate")
    return fake


# The client


def test_lists_are_complete_over_many_pages(fake: FakeSlack) -> None:
    fake.page_size = 2
    for number in range(5):
        fake.add_channel(f"C{number}", f"c{number}")
    times = [fake.say(GATE, f"Message {n}") for n in range(5)]
    replies = [fake.say(GATE, f"Reply {n}", thread=times[0]) for n in range(5)]
    slack = fake.slack()

    assert len(slack.channels()) == 6
    assert [m.ts for m in slack.history(GATE).messages] == times
    thread = slack.thread(GATE, times[0])
    assert thread is not None and [m.ts for m in thread] == [times[0], *replies]


@pytest.mark.parametrize("method", ["conversations.list", "conversations.history"])
@pytest.mark.parametrize(
    "broken",
    [
        refused("fatal_error"),
        httpx2.Response(200, json={"ok": True}),
        httpx2.Response(200, text="not json"),
        httpx2.Response(200, json={"ok": True, "messages": [], "channels": [], "has_more": True}),
        httpx2.Response(200, json={"ok": True, "messages": [{}], "channels": [{}]}),
        httpx2.ConnectError("secret-detail"),
    ],
)
def test_half_a_list_is_an_error(fake: FakeSlack, method: str, broken: Answer) -> None:
    fake.page_size = 1
    fake.add_channel("C2", "two")
    for _ in range(3):
        fake.say(GATE, "Hello")
    fake.fail(method, broken, times=100, skip=1)
    slack = fake.slack()

    with pytest.raises(SlackError) as caught:
        _ = slack.channels() if "list" in method else slack.history(GATE)

    assert "secret" not in str(caught.value)


def test_wait_is_as_long_as_slack_says(fake: FakeSlack) -> None:
    fake.fail("conversations.history", RATE_LIMIT, times=2)
    slack = fake.slack()

    slack.history(GATE)

    assert len(fake.waits) == 2 and all(7 <= wait < 8 for wait in fake.waits)


def test_waits_grow_and_end(fake: FakeSlack) -> None:
    fake.fail("conversations.history", refused("internal_error", 500), times=100)
    slack = fake.slack()

    with pytest.raises(SlackError):
        slack.history(GATE)

    assert fake.count("conversations.history") == 6
    assert [int(wait) for wait in fake.waits] == [1, 2, 4, 8, 16]


@pytest.mark.parametrize("unclear", [httpx2.ReadTimeout("x"), refused("internal_error", 500)])
def test_post_without_a_clear_answer_is_not_repeated(fake: FakeSlack, unclear: Answer) -> None:
    fake.fail("chat.postMessage", unclear)

    with pytest.raises(SlackError) as caught:
        fake.slack("seeder-token").post(GATE, "Hello", author="Ada")

    assert caught.value.may_have_worked
    assert fake.count("chat.postMessage") == 1


def test_post_is_repeated_after_a_rate_limit(fake: FakeSlack) -> None:
    fake.fail("chat.postMessage", RATE_LIMIT)

    fake.slack("seeder-token").post(GATE, "Hello", author="Ada")

    assert len(fake.channels[GATE].messages) == 1


def test_missing_thread_is_none_but_an_error_is_not(fake: FakeSlack) -> None:
    slack = fake.slack()

    assert slack.thread(GATE, "1.000000") is None
    assert slack.channel("CNOWHERE") is None
    fake.revoked["reader-token"] = "token_revoked"
    with pytest.raises(SlackError) as caught:
        slack.thread(GATE, "1.000000")
    assert caught.value.means_no_access
    with pytest.raises(SlackError):
        slack.channel(GATE)


def test_errors_and_logs_quote_nothing(fake: FakeSlack, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    fake.fail("chat.postMessage", RATE_LIMIT)
    fake.fail("chat.postMessage", httpx2.Response(200, json={"ok": False, "error": "Bad Secret!"}))

    with pytest.raises(SlackError) as caught:
        fake.slack("seeder-token").post(GATE, "secret-text", author="secret-name")

    for text in (str(caught.value), caplog.text):
        for secret in ("secret", "Secret", "seeder-token"):
            assert secret not in text


# The label


def info(**more: Any) -> ChannelInfo:
    values = {
        "id": GATE,
        "name": "gate",
        "is_private": False,
        "is_member": True,
        "is_shared": False,
        "is_direct": False,
        "is_archived": False,
        "creator": SEEDER,
        "topic": "",
    }
    return ChannelInfo(**{**values, **more})


def saved(label: str = "general", private: bool = False) -> SavedChannels:
    return SavedChannels(TEAM, "BSEEDER", {GATE: SavedChannel(label, private, "CLF001")})


def test_label_comes_from_the_saved_id_only() -> None:
    names = info(name="executive-office", topic="label: people")

    assert find_access(GATE, names, saved()).label == "general"


@pytest.mark.parametrize(
    ("channel", "private", "note"),
    [
        (None, False, "hidden from the reader"),
        (info(id="COTHER"), False, "hidden from the reader"),
        (info(is_member=False), False, "as a member"),
        (info(is_shared=True), False, "another organization"),
        (info(is_direct=True), False, "direct message"),
        (info(is_private=True), False, "was public and is private now"),
        (info(is_shared=True, is_private=True), True, "another organization"),
    ],
)
def test_channel_without_a_label(channel: ChannelInfo | None, private: bool, note: str) -> None:
    access = find_access(GATE, channel, saved("finance" if private else "general", private))

    assert access.label is None and note in access.note


def test_unknown_channel_has_no_label() -> None:
    access = find_access("CNEW", info(id="CNEW", name="general"), saved())

    assert access.label is None and "not in the list" in access.note


def test_private_channel_that_becomes_public_keeps_its_label() -> None:
    access = find_access(GATE, info(is_private=False), saved("finance", private=True))

    assert access.label == "finance" and "keeps its label" in access.note


def test_shared_is_noticed_in_every_form(fake: FakeSlack) -> None:
    names = ("is_shared", "is_ext_shared", "is_org_shared", "is_pending_ext_shared")
    for name in names:
        fake.channels[GATE].more = {name: True}
        channel = fake.slack().channel(GATE)
        assert channel is not None and channel.is_shared


def test_channel_without_the_private_field_is_an_error(fake: FakeSlack) -> None:
    fake.channels[GATE].more = {"is_private": None}
    fake.fail("conversations.info", httpx2.Response(200, json={"ok": True, "channel": {"id": "C"}}))

    with pytest.raises(SlackError):
        fake.slack().channel(GATE)


def test_channel_file(tmp_path: Path) -> None:
    file = tmp_path / "slack-channels.json"

    save_channels(file, saved())

    assert load_channels(file) == saved()
    assert stat.S_IMODE(file.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "change",
    [
        {"team": ""},
        {"seeder_bot": ""},
        {"channels": []},
        {"channels": [{"id": "C1", "label": "unknown", "private": False, "key": "A"}]},
        {"channels": [{"id": "C1", "label": "general", "private": "no", "key": "A"}]},
        {"channels": [{"id": "C1", "label": "general", "private": False, "key": "A"}] * 2},
        {
            "channels": [
                {"id": "C1", "label": "general", "private": False, "key": "A"},
                {"id": "C2", "label": "general", "private": False, "key": "A"},
            ]
        },
        {"channels": ["C1"]},
    ],
)
def test_channel_file_that_cannot_be_right(tmp_path: Path, change: dict[str, Any]) -> None:
    file = tmp_path / "slack-channels.json"
    save_channels(file, saved())
    file.write_text(json.dumps({**json.loads(file.read_text()), **change}))

    with pytest.raises(ChannelError):
        load_channels(file)


def test_reader_of_another_workspace_is_refused(fake: FakeSlack) -> None:
    settings = SlackSettings()
    settings.slack_folder.mkdir(parents=True)
    settings.tokens_file.write_text(json.dumps({"reader_bot_token": "reader-token"}))
    save_channels(settings.channels_file, saved())
    open_reader(settings, fake.client())
    fake.teams[READER] = "TOTHER"

    with pytest.raises(ChannelError, match="another workspace"):
        open_reader(settings, fake.client())


# Texts


@pytest.mark.parametrize(
    ("slack", "typed"),
    [
        ("Is 3 &lt; 4 &amp; 5 &gt; 4?", "Is 3 < 4 & 5 > 4?"),
        ("&amp;lt; stays", "&lt; stays"),
        ("Use <http://vpn-east.example|vpn-east.example>.", "Use vpn-east.example."),
        ("See <https://a.example/x?a=1&amp;b=2>", "See https://a.example/x?a=1&b=2"),
        ("The <https://a.example/x|plan>", "The plan (https://a.example/x)"),
        ("Write to <mailto:a@b.example|a@b.example>", "Write to a@b.example"),
        ("Ask <@UPERSON>", "Ask @Pia"),
        ("Ask <@UNOBODY>", "Ask @somebody"),
        ("In <#C1|dispatch>", "In #dispatch"),
        ("<!here> and <!subteam^S1|@ops>", "@here and @ops"),
        ("*Hot* :fire: _now_", "*Hot* :fire: _now_"),
    ],
)
def test_habits_of_slack_are_undone(slack: str, typed: str) -> None:
    assert own_text(slack, lambda user: "Pia" if user == PERSON else "") == typed


def test_a_misleading_link_shows_its_target() -> None:
    assert "evil.example" in own_text("<https://evil.example|good.example>", str)


def test_no_message_of_ours_is_changed_by_the_way_through_slack(
    fake: FakeSlack, larkfield: Any
) -> None:
    for message in larkfield.content.messages:
        fake.say(GATE, message.content.text)
    texts = [message.text for message in fake.slack().history(GATE).messages]

    for message, text in zip(larkfield.content.messages, texts, strict=True):
        assert own_text(text, str) == message.content.text
        assert own_text(escape(message.content.text), str) == message.content.text


def read(fake: FakeSlack) -> list[Any]:
    slack = fake.slack()
    return as_source_messages(
        slack.history(GATE).messages,
        channel_id=GATE,
        channel_name="gate",
        label="general",
        seeder_bot="BSEEDER",
        names=Names(slack),
    )


def test_only_the_own_text_is_used(fake: FakeSlack) -> None:
    preview = {"text": "secret", "fallback": "secret", "title": "secret"}
    fake.say(
        GATE,
        "See this",
        attachments=[{**preview, "is_msg_unfurl": True, "message_blocks": [preview]}],
        files=[{"name": "secret", "preview": "secret"}],
        blocks=[{"type": "section", "text": {"text": "secret"}}],
        subtype="file_share",
    )
    fake.say(GATE, "", attachments=[preview])
    fake.say(GATE, "", files=[preview], subtype="file_share")

    [message] = read(fake)

    assert message.text == "See this" and "secret" not in repr(message)


def test_notes_of_slack_itself_are_no_messages(fake: FakeSlack) -> None:
    for subtype in ("channel_join", "channel_topic", "tombstone", "reminder_add", "new_one"):
        fake.say(GATE, "Something", subtype=subtype)

    assert read(fake) == []


def test_original_time_and_author_count_for_the_seeder_only(fake: FakeSlack) -> None:
    metadata = message_metadata("CLF001:1700000000.000001", "1700000000.000001", "Ada Original")
    fake.say(GATE, "One", user=SEEDER, metadata=metadata)
    fake.say(GATE, "Two", user=PERSON, metadata=metadata)
    fake.say(GATE, "Three", user="UOTHER", metadata=metadata)
    fake.say(GATE, "Four", user=SEEDER)
    broken = {**metadata, "event_payload": {"sent_at": "soon", "author": "Ada"}}
    fake.say(GATE, "Five", user=SEEDER, metadata=broken)
    fake.say(GATE, "Six", user=SEEDER, metadata={**metadata, "event_type": "other"})

    fake.say(GATE, "Seven", user="UOTHER", username="Ada Original")
    fake.names["USILENT"] = ""
    fake.say(GATE, "Eight", user="USILENT")

    messages = read(fake)

    names = ["Ada Original", "Pia Person", "Other App", "Seeder App", "Seeder App", "Seeder App"]
    # Any app can write any name on a message, so the name of the app counts.
    names += ["Other App", "Unknown"]
    assert [message.author for message in messages] == names
    original = datetime.fromtimestamp(1700000000.000001, UTC)
    assert [message.created_at == original for message in messages] == [True] + [False] * 7
    assert all(message.created_at.year == 2027 for message in messages[1:])


def test_source_has_every_message_once(fake: FakeSlack) -> None:
    root = fake.say(GATE, "Question")
    fake.say(GATE, "Answer", thread=root, broadcast=True)
    fake.say(GATE, "Thanks", thread=root)
    fake.say(GATE, "Something else")
    fake.add_channel("CEXTRA", "general")
    fake.say("CEXTRA", "Not in the list")

    messages = list(SlackSource(fake.slack(), saved()).messages())

    assert [(m.text, m.thread_ts) for m in messages] == [
        ("Something else", None),
        ("Question", root),
        ("Answer", root),
        ("Thanks", root),
    ]
    assert {message.label for message in messages} == {"general"}


# The socket


def collect(feed: Feed, number: int) -> list[Received]:
    found: list[Received] = []
    end = time.monotonic() + 60  # Only reached if something is missing.
    while len(found) < number and time.monotonic() < end:
        if (received := feed.next(0.05)) is not None:
            found.append(received)
    assert len(found) == number
    return found


def test_events_are_acknowledged_and_passed_on(fake: FakeSlack) -> None:
    socket = FakeSocket()
    fake.sockets.append(socket)
    app = Slack(fake.client(), APP_TOKEN)

    with Feed(app.open_socket, lambda address: socket) as feed:
        fake.say(GATE, "Hello")
        hello, message = collect(feed, 2)

    assert hello.event is None
    assert message.event is not None and message.event["text"] == "Hello"
    assert [set(answer) for answer in socket.sent] == [{"envelope_id"}]
    assert socket.closed


def test_lost_connection_is_made_again_and_reported(
    fake: FakeSlack, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr("copilot.slack.socket._LONGEST_WAIT", 0.01)
    sockets = [FakeSocket() for _ in range(3)]
    sockets[0].end()
    sockets[1].waiting.put(OSError(f"lost {SECRET_ADDRESS}"))
    attempts: list[str] = []

    def connect(address: str) -> Socket:
        attempts.append(address)
        if len(attempts) == 3:
            raise TimeoutError(address)
        return sockets.pop(0)

    fake.fail("apps.connections.open", refused("internal_error", 500))
    app = Slack(fake.client(), APP_TOKEN, tries=1)
    with Feed(app.open_socket, connect) as feed:
        received = collect(feed, 3)

    assert all(item.event is None for item in received)
    assert attempts == [SECRET_ADDRESS] * 4
    assert "renews" in caplog.text and "OSError" in caplog.text and "TimeoutError" in caplog.text
    for secret in ("secret", "ticket", "app-token"):
        assert secret not in caplog.text
