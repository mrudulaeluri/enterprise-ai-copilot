"""Integration tests for the sync of Slack. Start the local stack with "make up" first.

Slack is a fake that lives in memory, so there is no network and no token. The database is a real
one, which is created for these tests and dropped at the end.
"""

import asyncio
import logging
import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any

import httpx2
import pytest
from fake_drive import FOLDERS, ROOT, FakeDrive, top
from fake_slack import (
    APP_TOKEN,
    PERSON,
    RATE_LIMIT,
    READER,
    SEEDER,
    TEAM,
    Answer,
    FakeSlack,
    FakeSocket,
    refused,
)
from fakes import FakeEmbedder
from psycopg import Connection, sql

from copilot.config import MigrationSettings
from copilot.database import connect_as_admin, create_pool
from copilot.drive.sync import DriveSync
from copilot.ingest import store_entries
from copilot.live import (
    WITHHELD,
    AccessLostError,
    AlreadyRunningError,
    LiveRows,
    StoppedError,
    prepare_database,
)
from copilot.permissions import load_permissions
from copilot.search import search
from copilot.slack import sync as sync_module
from copilot.slack.api import Slack, SlackError
from copilot.slack.channels import SavedChannel, SavedChannels
from copilot.slack.messages import message_metadata
from copilot.slack.socket import Feed, Received
from copilot.slack.sync import SlackSync

pytestmark = pytest.mark.integration

RULES = load_permissions()
PUBLIC = ("general", "operations")
OPEN, CLOSED = "CGENERAL", "CFINANCE"
SAVED = SavedChannels(
    TEAM,
    "BSEEDER",
    {
        f"C{label.upper()}": SavedChannel(label, label not in PUBLIC, f"CLF{number}")
        for number, label in enumerate(RULES.labels)
    },
)
TABLES = ("kb.documents", "kb.chunks", "sync.events", "sync.comparisons")


@pytest.fixture(scope="module")
def live_settings() -> Iterator[MigrationSettings]:
    name = f"slack_test_{secrets.token_hex(4)}"
    try:
        yield prepare_database(name)
    finally:
        with connect_as_admin(MigrationSettings()) as connection:
            connection.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
            )


@dataclass
class Live:
    """A fake Slack, a real index and a sync between them. Waiting takes no time."""

    fake: FakeSlack
    settings: MigrationSettings
    connection: Connection
    embedder: FakeEmbedder = field(default_factory=FakeEmbedder)
    now: float = 0

    def __post_init__(self) -> None:
        self.restart()

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def restart(self, interrupt: Callable[[], None] = lambda: None) -> None:
        """What a new process does. Nothing in memory survives, and no event waits for it."""
        self.fake.events.clear()
        self.sync = SlackSync(
            self.connection,
            Slack(self.fake.client(), "reader-token", self.sleep),
            SAVED,
            self.embedder,
            interrupt=interrupt,
            clock=lambda: self.now,
            sleep=self.sleep,
        )

    def deliver(self) -> None:
        """Slack sends its events, and the sync takes note of them."""
        events, self.fake.events = self.fake.events, []
        for event in events:
            self.sync.note(Received(event, datetime.now(UTC)))

    def round(self, seconds: float = 0) -> None:
        """Events arrive and are followed, for some seconds."""
        self.deliver()
        self.sync._work_until(self.now + seconds)

    def labels(self) -> dict[str, str]:
        rows = self.connection.execute(
            "SELECT external_id, label FROM kb.documents WHERE source = 'slack'"
        )
        return dict(rows.fetchall())

    def texts(self) -> set[str]:
        rows = self.connection.execute(
            "SELECT c.text FROM kb.chunks c JOIN kb.documents d ON d.external_id = c.document_id"
            " WHERE d.source = 'slack' AND d.label <> 'withheld'"
        )
        return {text for (text,) in rows}

    def texts_of(self, channel_id: str) -> str:
        rows = self.connection.execute(
            "SELECT text FROM kb.chunks WHERE starts_with(document_id, %s) AND label <> 'withheld'",
            (f"{channel_id}:",),
        )
        return "\n".join(text for (text,) in rows)

    def find(self, role: str, question: str = "gate code 4711") -> str:
        """All texts that a real search returns to the role, with both locks."""

        async def work() -> str:
            async with create_pool(self.settings) as pool:
                results = await search(pool, FakeEmbedder(), question, role=role, k=100)
                return "\n".join(sorted(result.text for result in results))

        return asyncio.run(work())

    def find_as_anybody(self) -> str:
        """No single role may read everything, so this is what all of them find together."""
        found = "\n".join(self.find(role) for role in RULES.roles).split("\n")
        return "\n".join(dict.fromkeys(found))

    def actions(self, external_id: str) -> list[str]:
        rows = self.connection.execute(
            "SELECT action FROM sync.events WHERE external_id = %s ORDER BY id", (external_id,)
        )
        return [action for (action,) in rows]

    def compared(self) -> datetime | None:
        row = self.connection.execute(
            "SELECT compared_at FROM sync.comparisons WHERE source = 'slack'"
        ).fetchone()
        return row[0] if row else None

    def everything(self, *tables: str) -> list[Any]:
        """Every row with the transaction that wrote it, so a repeated write shows up."""
        return [
            self.connection.execute(f"SELECT xmin::text, t::text FROM {t} t ORDER BY 2").fetchall()  # noqa: S608
            for t in tables or TABLES[:3]
        ]


@pytest.fixture
def live(live_settings: MigrationSettings) -> Iterator[Live]:
    fake = FakeSlack()
    for channel_id, channel in SAVED.channels.items():
        fake.add_channel(channel_id, channel.label, channel.is_private)
    with connect_as_admin(live_settings) as connection:
        connection.execute(
            "TRUNCATE kb.documents, sync.positions, sync.events, sync.comparisons CASCADE"
        )
        connection.execute("UPDATE kb.source_checks SET checked_at = NULL")
        yield Live(fake, live_settings, connection)


@dataclass
class Talk:
    """What is there when a test begins: in both channels a thread and one other message."""

    root: str
    reply: str
    single: str
    secret_root: str
    secret_reply: str
    secret_single: str


@pytest.fixture
def talk(live: Live) -> Talk:
    say = live.fake.say
    root = say(OPEN, "Where is the gate?")
    reply = say(OPEN, "In the north.", thread=root)
    single = say(OPEN, "The gate is blue.")
    secret_root = say(CLOSED, "Who has the gate code?")
    secret_reply = say(CLOSED, "The gate code is 4711.", thread=secret_root)
    secret_single = say(CLOSED, "The gate costs 900.")
    live.restart()
    live.sync.compare()
    assert live.labels() == {
        f"{OPEN}:{root}": "general",
        day(OPEN): "general",
        f"{CLOSED}:{secret_root}": "finance",
        day(CLOSED): "finance",
    }
    return Talk(root, reply, single, secret_root, secret_reply, secret_single)


def day(channel_id: str, ts: float = 1_800_000_000) -> str:
    return f"{channel_id}:{datetime.fromtimestamp(ts, UTC).date().isoformat()}"


# Who finds what


def test_every_message_gets_the_label_of_its_channel(live: Live) -> None:
    for channel_id in SAVED.channels:
        root = live.fake.say(channel_id, f"Question in {channel_id}")
        live.fake.say(channel_id, f"Answer in {channel_id}", thread=root)
        live.fake.say(channel_id, f"News in {channel_id}")

    live.sync.compare()

    for role in RULES.roles:
        found = live.find(role)
        for channel_id, channel in SAVED.channels.items():
            for word in ("Question", "Answer", "News"):
                expected = channel.label in RULES.readable_labels(role)
                assert (f"{word} in {channel_id}\n" in found + "\n") == expected


@pytest.mark.parametrize("with_event", [True, False])
def test_reply_in_a_private_thread_is_never_found_without_access(
    live: Live, talk: Talk, with_event: bool
) -> None:
    live.fake.say(CLOSED, "The new gate code is 8822.", thread=talk.secret_root)
    live.fake.say(CLOSED, "Also sent: 8833.", thread=talk.secret_root, broadcast=True)

    if with_event:
        live.round()
    else:
        live.restart()
        live.sync.compare()

    for role in RULES.roles:
        for question in ("8822 gate code", "8833", "Who has the gate code?"):
            found = live.find(role, question)
            allowed = RULES.can_read(role, "finance")
            assert ("8822" in found) == ("8833" in found) == ("4711" in found) == allowed
    assert live.labels()[f"{CLOSED}:{talk.secret_root}"] == "finance"


def test_preview_of_a_private_message_is_not_searchable(live: Live, talk: Talk) -> None:
    preview = {"text": "The gate code is 4711.", "fallback": "4711", "is_msg_unfurl": True}
    link = "See https://larkfield.example/archives/x"
    ts = live.fake.say(OPEN, link)
    forwarded = live.fake.say(OPEN, "Look", attachments=[{**preview, "is_share": True}])
    live.round()
    before = live.everything()
    # Slack adds the preview afterwards, and reports that as a change of the message.
    live.fake.change_quietly(OPEN, ts, attachments=[preview], blocks=[preview], files=[preview])

    live.round()

    assert live.everything() == before
    live.restart()
    live.sync.compare()
    assert live.everything() == before
    assert "4711" not in live.find("intern") and "Look" in live.find("intern")
    assert "4711" in live.find("manager")
    stored = live.connection.execute("SELECT string_agg(d::text, '') FROM kb.documents d")
    assert forwarded and "4711" not in str(stored.fetchone())


def test_reply_that_was_also_sent_to_the_channel_is_stored_once(live: Live, talk: Talk) -> None:
    live.fake.say(OPEN, "Also in the channel.", thread=talk.root, broadcast=True)

    live.round()
    live.restart()
    live.sync.compare()

    assert live.find_as_anybody().count("Also in the channel.") == 1
    count = live.connection.execute(
        "SELECT count(*) FROM kb.chunks WHERE text LIKE '%Also in the channel.%'"
    )
    assert count.fetchone() == (1,)


def test_seeded_messages_have_their_original_time_and_author(live: Live) -> None:
    old = datetime(2025, 3, 4, 9, 30, tzinfo=UTC)
    for minutes, text in ((0, "First"), (10, "Second"), (24 * 60, "Next day")):
        sent_at = f"{(old + timedelta(minutes=minutes)).timestamp():.6f}"
        metadata = message_metadata(f"CLF0:{sent_at}", sent_at, "Ada Original")
        live.fake.say(OPEN, text, user=SEEDER, metadata=metadata)
    live.sync.compare()

    rows = live.connection.execute(
        "SELECT external_id, authors, created_at FROM kb.documents ORDER BY 1"
    ).fetchall()

    assert [row[0] for row in rows] == [f"{OPEN}:2025-03-04", f"{OPEN}:2025-03-05"]
    assert rows[0][1:] == (["Ada Original"], old)


def test_edit_and_deletion_of_a_seeded_message(live: Live) -> None:
    """It belongs to a day of 2025, and Slack knows it under the time when it was posted."""
    times = []
    for minute, text in enumerate(("First 4711", "Second", "Third")):
        sent_at = f"{datetime(2025, 3, 4, 9, minute, tzinfo=UTC).timestamp():.6f}"
        metadata = message_metadata(f"CLF0:{sent_at}", sent_at, "Ada")
        times.append(live.fake.say(OPEN, text, user=SEEDER, metadata=metadata))
    live.restart()
    live.sync.compare()

    live.fake.edit(OPEN, times[0], "First 9999")
    live.round()
    assert live.texts() == {"Ada: First 9999\nAda: Second\nAda: Third"}
    live.fake.delete(OPEN, times[1])
    live.round()
    assert live.texts() == {"Ada: First 9999\nAda: Third"}
    assert set(live.labels()) == {f"{OPEN}:2025-03-04"}


# Events


def test_new_message(live: Live, talk: Talk) -> None:
    live.fake.say(OPEN, "The ramp is red.")

    live.round()

    assert "Pia Person: The ramp is red." in live.find("intern", "ramp")
    assert live.actions(day(OPEN)) == ["added", "edited"]
    assert WITHHELD not in str(live.everything("sync.events"))  # Nothing was taken away.


def test_first_reply_makes_a_thread_of_a_message(live: Live, talk: Talk) -> None:
    live.fake.say(OPEN, "And the door is green.", thread=talk.single)

    live.round()

    assert set(live.labels()) == {
        *(f"{OPEN}:{talk.root}", f"{OPEN}:{talk.single}"),
        *(f"{CLOSED}:{talk.secret_root}", day(CLOSED)),
    }
    assert live.find("intern").count("The gate is blue.") == 1


def test_last_reply_that_is_deleted_ends_the_thread(live: Live, talk: Talk) -> None:
    live.fake.delete(OPEN, talk.reply)

    live.round()

    assert f"{OPEN}:{talk.root}" not in live.labels()
    [text] = [t for t in live.texts() if "blue" in t]
    assert "Where is the gate?" in text and "north" not in live.find_as_anybody()


@pytest.mark.parametrize("which", ["secret_reply", "secret_single", "secret_root"])
def test_edit(live: Live, talk: Talk, which: str) -> None:
    live.fake.edit(CLOSED, getattr(talk, which), "Nothing to see")

    live.round()

    old = {"secret_reply": "4711", "secret_single": "900", "secret_root": "Who has"}[which]
    found = live.find("manager")
    assert old not in found and "Nothing to see" in found
    assert "Nothing to see" not in live.find("intern")


@pytest.mark.parametrize("which", ["secret_reply", "secret_single"])
def test_deletion(live: Live, talk: Talk, which: str) -> None:
    live.fake.delete(CLOSED, getattr(talk, which))

    live.round()

    assert {"secret_reply": "4711", "secret_single": "900"}[which] not in live.find_as_anybody()
    assert "Where is the gate?" in live.find_as_anybody()


def test_deleted_first_message_whose_replies_stay(live: Live, talk: Talk) -> None:
    live.fake.delete(CLOSED, talk.secret_root)

    live.round()

    assert "Who has the gate code?" not in live.find_as_anybody()
    assert "The gate code is 4711." in live.find("manager")
    assert "4711" not in live.find("intern")
    assert "message was deleted" not in live.find_as_anybody()
    # The replies stay one thread with the same label, also in a comparison.
    assert live.labels()[f"{CLOSED}:{talk.secret_root}"] == "finance"
    before = live.everything()
    live.restart()
    live.sync.compare()
    assert live.everything() == before
    live.fake.delete(CLOSED, talk.secret_reply)
    live.round()
    assert f"{CLOSED}:{talk.secret_root}" not in live.labels()


@pytest.mark.parametrize("order", [1, -1])
@pytest.mark.parametrize("times", [1, 3])
def test_events_may_come_twice_and_in_the_wrong_order(
    live: Live, talk: Talk, order: int, times: int
) -> None:
    new = live.fake.say(OPEN, "Draft one")
    live.fake.edit(OPEN, new, "Draft two")
    live.fake.edit(OPEN, new, "Final")
    gone = live.fake.say(OPEN, "Oops", thread=talk.root)
    live.fake.delete(OPEN, gone)
    live.fake.delete(CLOSED, talk.secret_reply)
    live.fake.events = live.fake.events[::order] * times

    live.round(seconds=60)

    found = live.find_as_anybody()
    assert "Final" in found
    for old in ("Draft", "Oops", "4711"):
        assert old not in found
    before = live.everything()
    live.restart()
    live.sync.compare()
    assert live.everything() == before


def test_second_event_writes_nothing(live: Live, talk: Talk) -> None:
    live.fake.edit(OPEN, talk.reply, "In the south.")
    events = list(live.fake.events)
    live.round()
    before = live.everything()

    live.fake.events = events * 2
    live.round()

    assert live.everything() == before


def test_event_is_only_a_hint(live: Live, talk: Talk) -> None:
    """What an event claims is never stored."""
    live.fake.say(OPEN, "The real text")
    for event in live.fake.events:
        event["text"] = "A made-up text"
    live.fake.events.append(
        {"type": "message", "channel": OPEN, "ts": "1700000000.000001", "text": "Invented"}
    )

    live.round(seconds=60)

    found = live.find_as_anybody()
    assert "The real text" in found and "made-up" not in found and "Invented" not in found


def test_slack_that_lags_behind_its_own_event(live: Live, talk: Talk) -> None:
    live.fake.delete(CLOSED, talk.secret_reply)
    live.fake.lag = 2

    live.round()

    assert "4711" not in live.find_as_anybody()  # Hidden until it is clear what is left.
    live.round(seconds=10)
    assert live.labels()[day(CLOSED)] == "finance"
    assert WITHHELD not in live.labels().values()
    assert "4711" not in str(live.everything("kb.chunks"))


def test_lag_after_the_first_message_of_a_thread_is_deleted(live: Live, talk: Talk) -> None:
    """Slack reports this as a change, so the event itself does not say that a text is gone."""
    live.fake.delete(CLOSED, talk.secret_root)
    assert [event["subtype"] for event in live.fake.events] == ["message_changed"]
    live.fake.lag = 2

    live.round()

    assert "Who has the gate code?" not in live.find_as_anybody()
    live.round(seconds=10)
    assert "Who has the gate code?" not in live.find_as_anybody()
    assert "4711" in live.find("manager")


@pytest.mark.parametrize("event", [{}, {"ts": "x"}, {"subtype": "message_changed"}])
def test_event_that_cannot_be_understood_leads_to_a_comparison(
    live: Live, talk: Talk, event: dict[str, Any]
) -> None:
    live.now += 1
    live.fake.say(OPEN, "Missed")
    live.fake.events = [{"type": "message", "channel": OPEN, **event}]
    live.deliver()

    live.sync.step()

    assert "Missed" in live.find("intern")


# Hidden first


def test_old_text_is_hidden_before_the_new_one_is_stored(
    live: Live, talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = []

    def store(*arguments: Any) -> None:
        with connect_as_admin(live.settings) as other:  # What everybody else sees right now.
            seen.append(
                other.execute(
                    "SELECT label FROM kb.documents WHERE external_id = %s",
                    (f"{CLOSED}:{talk.secret_root}",),
                ).fetchone()
            )
        store_entries(*arguments)

    monkeypatch.setattr(sync_module, "store_entries", store)
    live.fake.edit(CLOSED, talk.secret_reply, "The gate code is secret.")

    live.round()

    assert seen == [(WITHHELD,)]
    assert live.labels()[f"{CLOSED}:{talk.secret_root}"] == "finance"


@pytest.mark.parametrize("action", ["edit", "delete"])
@pytest.mark.parametrize(
    "problem", [RATE_LIMIT, refused("internal_error", 500), httpx2.ReadTimeout("x")]
)
def test_unreadable_change_hides_the_old_text_at_once(
    live: Live, talk: Talk, action: str, problem: Answer
) -> None:
    live.fake.fail("conversations.replies", problem, times=2)
    if action == "edit":
        live.fake.edit(CLOSED, talk.secret_reply, "The gate code is secret.")
    else:
        live.fake.delete(CLOSED, talk.secret_reply)

    live.round()

    assert "4711" not in live.find_as_anybody()
    assert live.labels()[f"{CLOSED}:{talk.secret_root}"] == WITHHELD
    live.round(seconds=30)
    assert WITHHELD not in live.labels().values()
    assert "4711" not in live.find_as_anybody()
    assert ("The gate code is secret." in live.find("manager")) == (action == "edit")


def test_unreadable_new_message_hides_nothing(live: Live, talk: Talk) -> None:
    live.fake.fail("conversations.replies", RATE_LIMIT, times=1)
    live.fake.say(CLOSED, "One more", thread=talk.secret_root)

    live.round()
    assert "4711" in live.find("manager")
    live.round(seconds=30)
    assert "One more" in live.find("manager")


# Channels


def test_closed_channel_is_gone_before_any_text_is_read(live: Live, talk: Talk) -> None:
    live.fake.channels[CLOSED].members.discard(READER)
    live.fake.requests.clear()

    live.sync.check_access()

    assert all(channel_id.startswith(OPEN) for channel_id in live.labels())
    assert live.fake.count("conversations.history") == live.fake.count("conversations.replies") == 0
    assert "4711" not in live.find_as_anybody()


@pytest.mark.parametrize(
    "change",
    [
        lambda c: setattr(c, "private", True),
        lambda c: c.more.update(is_ext_shared=True),
        lambda c: c.more.update(is_pending_ext_shared=True),
        lambda c: c.members.discard(READER),
    ],
)
def test_public_channel_that_must_not_be_read_any_more(
    live: Live, talk: Talk, change: Any, caplog: pytest.LogCaptureFixture
) -> None:
    change(live.fake.channels[OPEN])

    for _ in range(3):
        live.sync.check_access()

    assert set(live.labels()) == {f"{CLOSED}:{talk.secret_root}", day(CLOSED)}
    assert caplog.text.count("NOT SEARCHABLE") == 1  # Reported once.
    live.fake.say(OPEN, "Something new")
    live.round()
    live.sync.compare()
    assert "Something new" not in live.find_as_anybody()


def test_private_channel_that_becomes_public_keeps_its_label(
    live: Live, talk: Talk, caplog: pytest.LogCaptureFixture
) -> None:
    live.fake.channels[CLOSED].private = False

    for _ in range(3):
        live.sync.check_access()
    live.sync.compare()

    assert live.labels()[day(CLOSED)] == "finance"
    assert "4711" not in live.find("intern") and "4711" in live.find("manager")
    assert caplog.text.count("keeps its label") == 1 and "NOT SEARCHABLE" not in caplog.text


def test_unknown_channels_and_direct_messages(
    live: Live, talk: Talk, caplog: pytest.LogCaptureFixture
) -> None:
    live.fake.add_channel("CNEW", "general-2")
    live.fake.say("CNEW", "Hello 4711")
    live.fake.add_channel("D1", "", private=True, is_im=True)
    live.fake.say("D1", "Psst 4711")
    live.fake.events[-1]["channel_type"] = "im"

    live.sync.check_access()
    live.round()
    live.sync.compare()

    assert "Hello" not in live.find_as_anybody() and "Psst" not in live.find_as_anybody()
    assert caplog.text.count("channel CNEW is not in the list") == 1
    assert caplog.text.count("channel D1 is a direct message") == 1


def test_channel_that_opens_again_comes_back(live: Live, talk: Talk) -> None:
    live.fake.channels[CLOSED].members.discard(READER)
    live.now += 31
    live.sync.step()
    assert day(CLOSED) not in live.labels()
    live.fake.channels[CLOSED].members.add(READER)
    live.now += 31

    live.sync.step()  # Notices it,
    live.sync.step()  # and compares everything.

    assert live.labels()[day(CLOSED)] == "finance"
    assert "4711" in live.find("manager")


def test_new_name_of_a_channel_changes_the_title_and_not_the_label(live: Live, talk: Talk) -> None:
    live.fake.channels[CLOSED].name = "general-news"

    live.sync.check_access()
    live.sync.step()

    titles = live.connection.execute(
        "SELECT DISTINCT title, label FROM kb.documents WHERE starts_with(external_id, %s)",
        (CLOSED,),
    )
    assert titles.fetchall() == [("#general-news", "finance")]


def test_list_without_a_channel_does_not_decide_alone(live: Live, talk: Talk) -> None:
    before = live.everything()
    one = {"ok": True, "channels": [live.fake._info(live.fake.channels[OPEN], READER)]}
    live.fake.fail("conversations.list", httpx2.Response(200, json=one))

    live.sync.check_access()

    assert live.everything() == before


# Errors never remove anything


@pytest.mark.parametrize("method", ["list", "history", "replies"])
@pytest.mark.parametrize(
    "problem",
    [
        refused("internal_error", 500),
        refused("unknown_problem"),
        httpx2.Response(200, json={"ok": True}),
        httpx2.Response(200, json={"ok": True, "messages": [], "channels": [], "has_more": True}),
        httpx2.ConnectError("x"),
    ],
)
def test_error_in_a_comparison_removes_nothing(
    live: Live, talk: Talk, method: str, problem: Answer
) -> None:
    before = live.everything(*TABLES)
    compared = live.compared()
    live.fake.fail(f"conversations.{method}", problem, times=20)

    with pytest.raises(SlackError):
        live.sync.compare()

    assert live.everything(*TABLES) == before
    assert live.compared() == compared


def test_history_that_forgets_messages_removes_nothing(live: Live, talk: Talk) -> None:
    """A complete list that is wrong. Whatever it leaves out is read directly."""
    before = live.everything()
    nothing = {"ok": True, "messages": [], "has_more": False}
    live.fake.fail("conversations.history", httpx2.Response(200, json=nothing), channel=CLOSED)

    live.sync.compare()

    assert live.everything() == before


def test_history_that_forgets_one_message_of_a_day_removes_nothing(live: Live, talk: Talk) -> None:
    live.fake.say(CLOSED, "The door costs 50.")
    live.round()
    before = live.everything()
    messages = live.fake._messages(CLOSED)
    short = [m for m in messages if m["text"] != "The gate costs 900."]
    answer = httpx2.Response(200, json={"ok": True, "messages": short, "has_more": False})
    live.fake.fail("conversations.history", answer, channel=CLOSED)

    live.sync.compare()

    assert live.everything() == before


def test_long_day_and_long_thread_on_many_pages(live: Live, talk: Talk) -> None:
    live.fake.page_size = 3
    for number in range(20):
        live.fake.say(OPEN, f"Truck {number} has arrived at the dock.")
        live.fake.say(OPEN, f"Answer {number} about the gate.", thread=talk.root)

    live.restart()
    live.sync.compare()

    found = live.find("intern")
    for number in range(20):
        assert f"Truck {number} has" in found and f"Answer {number} about" in found
    live.fake.fail("conversations.replies", refused("internal_error"), times=20, skip=3)
    before = live.everything()
    with pytest.raises(SlackError):
        live.sync.compare()
    assert live.everything() == before


def test_reader_that_suddenly_sees_no_channel(live: Live, talk: Talk) -> None:
    for channel in live.fake.channels.values():
        channel.members.discard(READER)

    with pytest.raises(AccessLostError, match="4 conversations of Slack were made unsearchable"):
        live.sync.check_access()

    assert set(live.labels().values()) == {WITHHELD}
    assert all(live.find(role) == "" for role in RULES.roles)
    # With access again, only the labels come back.
    embedded = len(live.embedder.embedded)
    for channel in live.fake.channels.values():
        channel.members.add(READER)
    live.restart()
    live.sync.compare()
    assert "4711" in live.find("manager")
    assert len(live.embedder.embedded) == embedded


def test_reader_that_suddenly_sees_no_message(live: Live, talk: Talk) -> None:
    for channel in live.fake.channels.values():
        channel.messages.clear()

    with pytest.raises(AccessLostError, match="list of messages is empty"):
        live.sync.compare()

    assert set(live.labels().values()) == {WITHHELD}


@pytest.mark.parametrize("reason", ["token_revoked", "account_inactive", "missing_scope"])
def test_token_that_is_no_longer_accepted(live: Live, talk: Talk, reason: str) -> None:
    live.fake.revoked["reader-token"] = reason
    live.now += 31

    with pytest.raises(AccessLostError, match=reason):
        live.sync.step()

    assert set(live.labels().values()) == {WITHHELD}


# The free plan


def test_messages_that_slack_hides_leave_search_and_are_explained(
    live: Live, talk: Talk, caplog: pytest.LogCaptureFixture
) -> None:
    live.fake.now += 24 * 60 * 60
    live.fake.say(OPEN, "A message of today")
    live.restart()
    live.sync.compare()
    live.fake.hidden_before = live.fake.now - 60

    live.sync.compare()

    assert live.find_as_anybody() == "Pia Person: A message of today"
    assert "older than 90 days, because of the free plan" in caplog.text
    assert "4 conversations this time" in caplog.text
    live.fake.hidden_before = live.fake.now + 60
    live.sync.compare()  # Everything is hidden, which is no loss of access.
    assert live.labels() == {}


# Comparisons


def test_missed_events_are_found_by_a_comparison(live: Live, talk: Talk) -> None:
    live.fake.edit(OPEN, talk.single, "The gate is yellow.")
    live.fake.delete(CLOSED, talk.secret_reply)
    live.fake.delete(CLOSED, talk.secret_single)
    live.fake.say(OPEN, "It has a bell.", thread=talk.root)
    live.fake.events.clear()

    live.sync.compare()

    found = live.find_as_anybody()
    assert "yellow" in found and "bell" in found
    assert "blue" not in found and "4711" not in found and "900" not in found


def test_comparison_without_changes_writes_nothing_but_its_time(live: Live, talk: Talk) -> None:
    before, compared = live.everything(), live.compared()
    embedded = len(live.embedder.embedded)

    live.sync.compare()
    live.restart()
    live.sync.compare()

    assert live.everything() == before
    assert len(live.embedder.embedded) == embedded
    later = live.compared()
    assert compared is not None and later is not None and later > compared


def test_comparison_stays_within_the_rate_limit(live: Live) -> None:
    for number in range(30):
        root = live.fake.say(OPEN, f"Question {number}")
        live.fake.say(OPEN, f"Answer {number}", thread=root)

    live.sync.compare()

    assert live.fake.count("conversations.replies") == 30
    assert live.now >= 30 * 60 / 55  # Slack allows about 50 a minute, and a few more at once.


def test_change_during_a_comparison_is_not_overwritten(live: Live, talk: Talk) -> None:
    """The list was read before the message was deleted. The deletion must win."""
    live.fake.say(OPEN, "Another one 7777")
    live.restart()
    original = live.sync._slack.history

    def history(channel_id: str, *span: str) -> Any:
        result = original(channel_id, *span)
        if channel_id == list(SAVED.channels)[-1] and not span:
            monkey.undo()
            live.fake.delete(OPEN, talk.single)
            live.fake.say(OPEN, "Late reply", thread=talk.root)
            live.deliver()
        return result

    monkey = pytest.MonkeyPatch()
    monkey.setattr(live.sync._slack, "history", history)

    live.sync.compare()

    found = live.find_as_anybody()
    assert "blue" not in found and "7777" in found and "Late reply" in found


def test_events_are_followed_during_a_comparison(live: Live, talk: Talk) -> None:
    """The reads of the threads take minutes, and a deletion cannot wait for them."""
    for number in range(5):
        root = live.fake.say(OPEN, f"Question {number}")
        live.fake.say(OPEN, f"Answer {number}", thread=root)
    live.restart()
    original = Slack.thread
    calls: list[str] = []

    def thread(slack: Slack, channel_id: str, root: str) -> Any:
        calls.append(root)
        if len(calls) == 2:
            live.fake.delete(CLOSED, talk.secret_single)
            live.deliver()
        if len(calls) == 3:
            assert "900" not in live.find_as_anybody()
        return original(slack, channel_id, root)

    with pytest.MonkeyPatch.context() as monkey:
        monkey.setattr(Slack, "thread", thread)
        live.sync.compare()

    assert len(calls) > 3


def test_access_is_checked_during_a_comparison(live: Live, talk: Talk) -> None:
    for number in range(40):
        root = live.fake.say(OPEN, f"Question {number}")
        live.fake.say(OPEN, f"Answer {number}", thread=root)
    live.restart()
    live.fake.requests.clear()

    live.sync.compare()

    assert live.fake.count("conversations.list") >= 2


def test_time_of_the_comparison_is_saved_last(
    live: Live, talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    compared = live.compared()
    live.fake.say(OPEN, "New", thread=talk.root)
    monkeypatch.setattr(live.sync, "_read_thread", lambda *_: 1 / 0)

    with pytest.raises(ZeroDivisionError):
        live.sync.compare()

    assert live.compared() == compared


def test_step_compares_regularly_and_soon_after_an_error(live: Live, talk: Talk) -> None:
    live.restart()
    live.sync.step()
    first = live.compared()
    live.sync.step()
    assert live.compared() == first
    live.now += 601
    live.fake.fail("conversations.history", refused("unknown_problem"))
    live.sync.step()  # Fails, and is only logged.
    assert live.compared() == first
    live.now += 61
    live.sync.step()
    assert live.compared() != first


def test_comparisons_start_4_minutes_apart(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    """Counted from start to start, however long one takes."""
    for number in range(60):
        root = live.fake.say(OPEN, f"Question {number}")
        live.fake.say(OPEN, f"Answer {number}", thread=root)
    live.restart()
    starts: list[float] = []
    original = live.sync.compare

    def compare() -> None:
        starts.append(live.now)
        original()

    monkeypatch.setattr(live.sync, "compare", compare)
    while live.now < 800:
        live.sync.step()

    assert len(starts) == 4 and starts[0] == 0
    gaps = [later - earlier for earlier, later in pairwise(starts)]
    assert all(240 <= gap < 243 for gap in gaps)


@pytest.mark.parametrize("which", ["thread", "day", "one of a day"])
def test_what_is_gone_leaves_before_the_threads_are_read(live: Live, which: str) -> None:
    """Without its event, a deletion would else wait for minutes behind every thread."""
    for number in range(20):
        root = live.fake.say(OPEN, f"Question {number}")
        live.fake.say(OPEN, f"Answer {number}", thread=root)
    if which == "thread":
        ts = live.fake.say(CLOSED, "Gone 5555")
        reply = live.fake.say(CLOSED, "Gone too 5555", thread=ts)
    else:
        ts = live.fake.say(CLOSED, "Gone 5555")
        if which == "one of a day":
            live.fake.say(CLOSED, "This one stays")
    live.restart()
    live.sync.compare()
    if which == "thread":
        live.fake.delete(CLOSED, reply)
    live.fake.delete(CLOSED, ts)
    live.fake.events.clear()
    seen: list[bool] = []
    original = Slack.thread

    def thread(slack: Slack, channel_id: str, root: str) -> Any:
        if channel_id == OPEN:
            seen.append("5555" in live.find("manager"))
        return original(slack, channel_id, root)

    with pytest.MonkeyPatch.context() as monkey:
        monkey.setattr(Slack, "thread", thread)
        live.sync.compare()

    assert seen == [False] * 20


def test_events_are_followed_while_a_comparison_waits_for_the_rate_limit(
    live: Live, talk: Talk
) -> None:
    live.fake.fail(
        "conversations.replies", refused("ratelimited", 429, **{"Retry-After": "30"}), channel=OPEN
    )
    original = live.sync._take_events
    gone_after: list[float] = []

    def take_events(timeout: float) -> None:
        if not gone_after and live.fake.count("conversations.replies") > replies:
            live.fake.delete(CLOSED, talk.secret_single)
            live.deliver()
            gone_after.append(live.now)
        original(timeout)
        if len(gone_after) == 1 and "900" not in live.texts_of(CLOSED):
            gone_after.append(live.now)

    replies = live.fake.count("conversations.replies")
    with pytest.MonkeyPatch.context() as monkey:
        monkey.setattr(live.sync, "_take_events", take_events)
        live.sync.compare()

    assert len(gone_after) == 2 and gone_after[1] - gone_after[0] < 5


# Many changes at once


def test_removals_do_not_wait_behind_new_texts(
    live: Live, talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(20):
        live.fake.say(OPEN, f"News {number}", thread=talk.root)
        live.fake.say(CLOSED, f"Numbers {number}")
    live.fake.edit(OPEN, talk.single, "The gate is yellow.")
    live.fake.delete(CLOSED, talk.secret_reply)
    order: list[str] = []
    original = live.sync._follow

    def follow(hint: Any) -> None:
        order.append("gone" if hint.gone else "edited" if hint.takes_away else "new")
        original(hint)

    monkeypatch.setattr(live.sync, "_follow", follow)

    live.round()

    assert order[0] == "gone" and order.index("new") > max(
        i for i, kind in enumerate(order) if kind != "new"
    )
    found = live.find("manager")
    assert "4711" not in found and "blue" not in found and "yellow" in found
    assert all(f"News {n}" in found and f"Numbers {n}" in found for n in range(20))


def test_deletion_that_arrives_among_new_texts_is_followed_next(
    live: Live, talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    for channel_id in list(SAVED.channels)[:6]:
        live.fake.say(channel_id, "News")
    live.deliver()
    order: list[str] = []
    original = live.sync._follow

    def follow(hint: Any) -> None:
        order.append("gone" if hint.gone else "new")
        original(hint)
        if len(order) == 1:
            live.fake.delete(CLOSED, talk.secret_reply)

    monkeypatch.setattr(live.sync, "_follow", follow)
    monkeypatch.setattr(live.sync, "_take_events", lambda _: live.deliver())

    live.sync.follow_hints()

    assert order[:2] == ["new", "gone"]
    assert "4711" not in live.find_as_anybody() and not live.sync._hints
    assert all("News" in live.texts_of(channel_id) for channel_id in list(SAVED.channels)[:6])


def test_many_messages_in_one_conversation_are_read_once(live: Live, talk: Talk) -> None:
    """Slack allows about 50 requests a minute, and 50 messages must not need 150."""
    for number in range(50):
        live.fake.say(OPEN, f"Number {number} is here")
    live.fake.requests.clear()

    live.round()

    assert live.fake.count("conversations.history") <= 3
    assert all(f"Number {number} is here" in live.find("intern") for number in range(50))


@pytest.mark.parametrize("action", ["change", "delete"])
def test_change_after_the_read_is_not_taken_for_done(
    live: Live, talk: Talk, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    """The first event reads the whole day. What happens after that needs another look."""
    first = live.fake.say(OPEN, "Number 1111")
    second = live.fake.say(OPEN, "Number 2222")
    live.deliver()
    original = live.sync._follow
    followed: list[str] = []

    def follow(hint: Any) -> None:
        original(hint)
        followed.append(hint.ts)
        if len(followed) == 1:
            # Slack does not mark this as an edit, so the event is all there is to see.
            if action == "change":
                live.fake.change_quietly(OPEN, second, text="Number 3333")
            else:
                live.fake.delete(OPEN, second)
            live.deliver()

    monkeypatch.setattr(live.sync, "_follow", follow)

    live.sync._work_until(live.now)

    assert followed == [first, second]
    found = live.find("intern")
    assert "1111" in found and "2222" not in found
    assert ("3333" in found) == (action == "change")


def test_comparison_hides_what_was_lost_before_it_stores_what_is_new(
    live: Live, talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    for channel_id in SAVED.channels:
        if channel_id != CLOSED:
            live.fake.say(channel_id, f"News in {channel_id}")
    live.fake.say(CLOSED, "This one stays")
    live.fake.delete(CLOSED, talk.secret_single)
    live.fake.events.clear()
    seen: list[bool] = []
    original = live.embedder.embed

    def embed(texts: Any) -> Any:
        seen.append("The gate costs 900." in "".join(live.texts()))
        return original(texts)

    monkeypatch.setattr(live.embedder, "embed", embed)

    live.sync.compare()

    assert len(seen) == len(SAVED.channels) and not any(seen)


# When the source was last checked


def checked(live: Live) -> datetime | None:
    row = live.connection.execute(
        "SELECT checked_at FROM kb.source_checks WHERE source = 'slack'"
    ).fetchone()
    assert row is not None
    moment: datetime | None = row[0]
    return moment


@pytest.mark.parametrize(
    "method", ["conversations.list", "conversations.history", "conversations.replies"]
)
def test_only_a_complete_comparison_without_errors_counts(
    live: Live, talk: Talk, method: str
) -> None:
    first = checked(live)
    assert first is not None
    live.fake.say(OPEN, "New")
    live.round(seconds=31)  # Events and access alone do not count.
    assert checked(live) == first

    live.fake.fail(method, refused("unknown_problem"))
    with pytest.raises(SlackError):
        live.sync.compare()
    assert checked(live) == first

    live.sync.compare()
    second = checked(live)
    assert second is not None and second > first


def test_check_counts_from_the_start_of_the_comparison(
    live: Live, talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed: list[Any] = []
    original = live.sync._slack.channels

    def channels() -> Any:
        listed.append(live.connection.execute("SELECT clock_timestamp()").fetchone())
        return original()

    monkeypatch.setattr(live.sync._slack, "channels", channels)

    live.sync.compare()

    moment = checked(live)
    assert moment is not None and moment < listed[0][0]


def test_stopped_sync_hides_slack_and_a_new_start_brings_it_back(live: Live, talk: Talk) -> None:
    assert "4711" in live.find("manager") and "blue" in live.find("intern")
    live.fake.delete(CLOSED, talk.secret_reply)
    live.connection.execute(
        "UPDATE kb.source_checks SET checked_at = checked_at - interval '16 minutes'"
    )
    assert all(live.find(role) == "" for role in RULES.roles)

    live.restart()
    live.sync.check_access()
    assert live.find("manager") == ""  # The labels are right, but a removal could be missing.
    live.sync.compare()

    assert "blue" in live.find("intern") and "4711" not in live.find_as_anybody()


# A crash between two steps


def test_crash_anywhere_leaves_nothing_wrong(live: Live, talk: Talk) -> None:
    """The sync is stopped at every single place where it can be, and started again."""

    def change(number: int) -> None:
        live.fake.edit(CLOSED, talk.secret_reply, f"The gate code is A{number}.")
        live.fake.edit(OPEN, talk.single, f"The gate has colour B{number}.")

    for number in range(1, 40):
        change(number)
        left = [number]

        def interrupt(left: list[int] = left) -> None:
            left[0] -= 1
            if left[0] == 0:
                raise StoppedError

        live.restart(interrupt)
        try:
            live.sync.compare()
            finished = True
        except StoppedError:
            finished = False
        live.restart()
        live.sync.compare()
        found = live.find_as_anybody()
        assert f"A{number}." in found and f"B{number}." in found
        assert "4711" not in found and f"A{number - 1}." not in found
        assert set(live.labels().values()) == {"general", "finance"}
        if finished:
            return
    raise AssertionError("the comparison never came to its end")


@pytest.mark.parametrize("place", ["store", "record"])
def test_crash_while_a_text_is_stored(live: Live, talk: Talk, place: str) -> None:
    live.fake.edit(CLOSED, talk.secret_reply, "The gate code is secret.")

    def crash(*_: object) -> None:
        raise ZeroDivisionError

    with pytest.MonkeyPatch.context() as patch:
        if place == "store":
            patch.setattr(sync_module, "store_entries", crash)
        else:
            patch.setattr(LiveRows, "record", crash)
        with pytest.raises(ZeroDivisionError):
            live.round()

    if place == "store":
        assert "4711" not in live.find_as_anybody()
    else:  # A change that cannot be recorded does not happen.
        assert live.labels()[f"{CLOSED}:{talk.secret_root}"] == "finance"
    live.restart()
    live.sync.compare()
    assert "The gate code is secret." in live.find("manager")
    assert "4711" not in live.find_as_anybody()


# Records and logs


def test_every_change_has_its_times(live: Live, talk: Talk) -> None:
    live.fake.edit(CLOSED, talk.secret_reply, "The gate code is secret.")
    happened = datetime.fromtimestamp(live.fake.now, UTC)
    live.round()

    rows = live.connection.execute(
        "SELECT source, action, old_label, new_label, happened_at, noticed_at, done_at"
        " FROM sync.events WHERE external_id = %s ORDER BY id",
        (f"{CLOSED}:{talk.secret_root}",),
    ).fetchall()

    assert [row[:4] for row in rows] == [
        ("slack", "added", None, "finance"),
        ("slack", "withheld", "finance", WITHHELD),
        ("slack", "edited", "finance", "finance"),
    ]
    for *_, when, noticed, done in rows[1:]:
        assert when == happened
        assert isinstance(noticed, datetime) and noticed < done


def test_logs_contain_no_name_and_no_text(live: Live, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    live.fake.channels[OPEN].name = "marrowbone"
    live.fake.channels[OPEN].topic = "Marrowbone"
    live.fake.names[PERSON] = "Marrowbone"
    root = live.fake.say(OPEN, "Marrowbone")
    live.fake.say(OPEN, "Marrowbone", thread=root)
    live.fake.add_channel("CNEW", "marrowbone-2")
    live.fake.fail("conversations.history", refused("internal_error", 500))
    live.sync.compare()
    live.fake.edit(OPEN, root, "Marrowbone 2")
    live.fake.fail("conversations.replies", RATE_LIMIT, times=2)
    live.round(seconds=30)
    live.fake.channels[OPEN].more = {"is_ext_shared": True}
    live.sync.check_access()

    assert "added" in caplog.text and "next try" in caplog.text and "edited" in caplog.text
    for secret in ("arrowbone", "reader-token", "secret-detail"):
        assert secret not in caplog.text


# Slack and Drive in one database


def test_sources_do_not_touch_each_other(live: Live, talk: Talk) -> None:
    google = FakeDrive()
    google.add("doc", top("finance"), "The gate code is 4711.", "Gate")
    drive = DriveSync(live.connection, google.drive(), FOLDERS, live.embedder)
    drive.check()
    drive.fetch()
    documents = "(SELECT * FROM kb.documents WHERE source = 'drive')"
    chats = "(SELECT * FROM kb.documents WHERE source = 'slack')"

    def rows(which: str) -> list[Any]:
        return live.connection.execute(f"SELECT t::text FROM {which} t ORDER BY 1").fetchall()  # noqa: S608

    before_drive, before_slack = rows(documents), rows(chats)
    assert len(before_drive) == 1 and len(before_slack) == 4

    live.sync.compare()
    google.share(ROOT, False)
    with pytest.raises(AccessLostError):
        drive.check()
    assert rows(chats) == before_slack
    for channel in live.fake.channels.values():
        channel.members.discard(READER)
    google_rows = rows(documents)
    with pytest.raises(AccessLostError):
        live.sync.check_access()
    assert rows(documents) == google_rows
    assert live.compared() is not None


def test_second_sync_of_the_same_source_is_refused(live: Live) -> None:
    with (
        connect_as_admin(live.settings) as other,
        pytest.raises(AlreadyRunningError),
    ):
        SlackSync(other, live.fake.slack(), SAVED, FakeEmbedder())


# Together with the socket


def test_lost_connection_is_followed_by_a_comparison(
    live: Live, talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("copilot.slack.socket._LONGEST_WAIT", 0.01)
    monkeypatch.setattr(sync_module, "THREAD_SECONDS", 0)
    sockets: list[FakeSocket] = []

    def connect(_: str) -> FakeSocket:
        sockets.append(FakeSocket())
        live.fake.sockets = [sockets[-1]]
        return sockets[-1]

    with Feed(Slack(live.fake.client(), APP_TOKEN).open_socket, connect) as feed:
        sync = SlackSync(
            live.connection, live.fake.slack(), SAVED, live.embedder, feed, sleep=lambda _: None
        )
        sync.step()
        live.fake.say(OPEN, "Told by an event")
        until(sync, lambda: "Told by an event" in str(live.texts()))
        live.fake.sockets = []
        live.fake.say(OPEN, "Nobody was told")
        sockets[-1].waiting.put(ConnectionError("lost"))
        until(sync, lambda: "Nobody was told" in str(live.texts()))

    assert len(sockets) == 2 and len(sockets[0].sent) == 1


def until(sync: SlackSync, condition: Callable[[], bool]) -> None:
    for _ in range(20):
        if condition():
            return
        sync.step()
    raise AssertionError("it did not happen")
