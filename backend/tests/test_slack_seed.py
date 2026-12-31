"""Tests for the program that fills Slack, and for the comparison with the originals."""

import dataclasses
import json
from typing import Any

import httpx2
import pytest
from fake_slack import PERSON, RATE_LIMIT, READER, SEEDER, Answer, FakeSlack, refused

from copilot.config import SlackSettings
from copilot.slack.api import SlackError
from copilot.slack.channels import SavedChannels, load_channels
from copilot.slack.messages import message_metadata
from copilot.slack.source import SlackSource
from larkfield import slack_seed
from larkfield.content import Channel, Content, Message
from larkfield.load import Larkfield
from larkfield.slack_compare import compare
from larkfield.slack_seed import Seeder, SeedError


@pytest.fixture
def fake() -> FakeSlack:
    fake = FakeSlack()
    # What every new workspace has: a channel for everybody, with nothing but notes of Slack.
    fake.add_channel("CDEFAULT", "all-larkfield", members={PERSON})
    fake.say("CDEFAULT", "Pia has joined the channel", subtype="channel_join")
    return fake


@pytest.fixture
def some(larkfield: Larkfield) -> tuple[tuple[Channel, ...], tuple[Message, ...]]:
    """A public and a private channel with a few threads."""
    channels = tuple(c for c in larkfield.content.channels if c.id in ("CLF001", "CLF009"))
    messages = []
    for channel in channels:
        messages += [m for m in larkfield.content.messages if m.channel_id == channel.id][:25]
    assert any(message.is_reply for message in messages)
    return channels, tuple(sorted(messages, key=lambda m: float(m.ts)))


class Workspace:
    """Remembers what a run saves, as the file does."""

    def __init__(self, fake: FakeSlack) -> None:
        self.fake = fake
        self.saved: SavedChannels | None = None

    def seeder(self) -> Seeder:
        slack = self.fake.slack("seeder-token")
        return Seeder(
            slack,
            slack.identity(),
            self.fake.slack("reader-token").identity(),
            save=lambda saved: setattr(self, "saved", saved),
            saved=self.saved,
            sleep=lambda _: None,
        )

    def ours(self) -> list[dict[str, Any]]:
        return [
            message
            for channel in self.fake.channels.values()
            for message in channel.messages.values()
            if "metadata" in message
        ]

    def writes(self) -> int:
        reading = {"auth.test", "conversations.list", "conversations.info"}
        reading |= {"conversations.history", "conversations.replies"}
        return sum(method not in reading for method, _ in self.fake.requests)


@pytest.fixture
def workspace(fake: FakeSlack) -> Workspace:
    return Workspace(fake)


def test_everything_comes_back_as_it_was(workspace: Workspace, larkfield: Larkfield) -> None:
    content = larkfield.content
    saved = workspace.seeder().seed(content.channels, content.messages)

    result = compare(
        content,
        SlackSource(workspace.fake.slack(), saved).messages(),
        lambda text: len(text.split()),
        256,
    )

    assert result.differences == []
    assert result.messages == result.equal_messages == 1245
    assert result.conversations == result.equal_conversations > 600
    assert result.chunks == result.equal_chunks >= result.conversations


def test_channels_are_as_in_our_data(workspace: Workspace, larkfield: Larkfield) -> None:
    channels = larkfield.content.channels

    saved = workspace.seeder().seed(channels, ())

    assert len(saved.channels) == 12
    assert saved == workspace.saved
    for channel_id, entry in saved.channels.items():
        [ours] = [channel for channel in channels if channel.id == entry.key]
        there = workspace.fake.channels[channel_id]
        assert (there.name, there.private, there.topic) == (ours.name, ours.is_private, ours.topic)
        assert there.members == {SEEDER, READER}
        assert (entry.label, entry.is_private) == (ours.label, ours.is_private)


def test_slack_gets_no_label_no_fact_and_no_preview(workspace: Workspace, some: Any) -> None:
    workspace.seeder().seed(*some)

    posts = [v for method, v in workspace.fake.requests if method == "chat.postMessage"]
    assert len(posts) == len(some[1])
    for post, message in zip(posts, some[1], strict=True):
        assert set(post) - {"thread_ts"} == {
            *("channel", "text", "username", "unfurl_links", "unfurl_media", "metadata")
        }
        assert post["unfurl_links"] is False and post["unfurl_media"] is False
        assert post["username"] == message.author
        assert post["metadata"]["event_payload"] == {
            "message_id": f"{message.channel_id}:{message.ts}",
            "sent_at": message.ts,
            "author": message.author,
        }


def test_order_and_threads_stay(workspace: Workspace, some: Any) -> None:
    workspace.seeder().seed(*some)

    ids = [m["metadata"]["event_payload"]["message_id"] for m in workspace.ours()]
    times = {m["metadata"]["event_payload"]["message_id"]: m for m in workspace.ours()}
    assert len(ids) == len(set(ids)) == len(some[1])
    ordered = sorted(times, key=lambda name: float(times[name]["ts"]))
    assert ordered == [f"{m.channel_id}:{m.ts}" for m in some[1]]
    for message in some[1]:
        if message.is_reply:
            there = times[f"{message.channel_id}:{message.ts}"]
            assert there["thread_ts"] == times[f"{message.channel_id}:{message.thread_ts}"]["ts"]


@pytest.mark.parametrize(
    "change",
    [
        lambda fake: setattr(fake, "team", "Another Company"),
        lambda fake: fake.teams.update({READER: "TOTHER"}),
        lambda fake: fake.teams.update({SEEDER: "TOTHER"}),
    ],
)
def test_wrong_workspace_is_refused_before_anything_is_written(
    workspace: Workspace, some: Any, change: Any
) -> None:
    change(workspace.fake)

    with pytest.raises(SeedError):
        workspace.seeder().seed(*some)

    assert workspace.writes() == 0


def test_second_run_writes_nothing(workspace: Workspace, some: Any) -> None:
    workspace.seeder().seed(*some)
    before = json.dumps([c.messages for c in workspace.fake.channels.values()])

    again = workspace.seeder()
    again.seed(*some)

    assert (again.report.created, again.report.existing) == (0, len(some[1]))
    assert json.dumps([c.messages for c in workspace.fake.channels.values()]) == before


@pytest.mark.parametrize("stop", [0, 1, 7, 30])
def test_run_continues_after_a_stop(workspace: Workspace, some: Any, stop: int) -> None:
    refusal = refused("restricted_action")
    workspace.fake.fail("chat.postMessage", refusal, skip=stop)
    with pytest.raises(SlackError):
        workspace.seeder().seed(*some)
    assert len(workspace.ours()) == stop

    workspace.seeder().seed(*some)

    ids = [m["metadata"]["event_payload"]["message_id"] for m in workspace.ours()]
    assert len(ids) == len(set(ids)) == len(some[1])


@pytest.mark.parametrize("posted", [True, False])
@pytest.mark.parametrize("problem", [httpx2.ReadTimeout("x"), refused("internal_error", 500)])
@pytest.mark.parametrize("number", [0, 3, 12])
def test_post_without_a_clear_answer_never_makes_two(
    workspace: Workspace, some: Any, posted: bool, problem: Answer, number: int
) -> None:
    """Whether or not Slack has posted the message before the answer was lost."""
    fake, left = workspace.fake, [number]

    def lose(request: httpx2.Request, values: dict[str, Any]) -> Answer | None:
        if "chat.postMessage" not in str(request.url) or left[0] < 0:
            return None
        left[0] -= 1
        if left[0] >= 0:
            return None
        if posted:
            fake._chat_postMessage(SEEDER, values)
        return problem

    fake.faults.append(lose)

    workspace.seeder().seed(*some)

    ids = [m["metadata"]["event_payload"]["message_id"] for m in workspace.ours()]
    assert len(ids) == len(set(ids)) == len(some[1])


def test_blocked_volume_stops_cleanly(workspace: Workspace, some: Any) -> None:
    workspace.fake.fail("chat.postMessage", refused("message_limit_exceeded"), times=9, skip=5)

    with pytest.raises(SeedError, match="does not accept more messages"):
        workspace.seeder().seed(*some)

    assert workspace.fake.count("chat.postMessage") == 6
    assert len(workspace.ours()) == 5


def test_rate_limit_only_slows_it_down(workspace: Workspace, some: Any) -> None:
    workspace.fake.fail("chat.postMessage", RATE_LIMIT, times=3, skip=4)

    workspace.seeder().seed(*some)

    assert len(workspace.ours()) == len(some[1])


def test_default_channel_may_be_used(workspace: Workspace, some: Any) -> None:
    fake = workspace.fake
    fake.add_channel("CGENERAL", "general", members={PERSON})
    fake.say("CGENERAL", "Pia has joined the channel", subtype="channel_join")

    saved = workspace.seeder().seed(*some)

    assert saved.channels["CGENERAL"].key == "CLF001"
    assert {SEEDER, READER} <= fake.channels["CGENERAL"].members
    fake.say("CGENERAL", "Hi, I am new here")
    again = workspace.seeder()
    again.seed(*some)  # It is ours now, whatever people write into it.
    assert again.report.created == 0


@pytest.mark.parametrize("thread", [False, True])
def test_channel_with_a_message_of_a_person_is_left_alone(
    workspace: Workspace, some: Any, thread: bool
) -> None:
    fake = workspace.fake
    fake.add_channel("CGENERAL", "general", members={PERSON})
    root = fake.say("CGENERAL", "Hi")
    if thread:
        fake.say("CGENERAL", "Hello", thread=root)

    with pytest.raises(SeedError, match="message that a person has written"):
        workspace.seeder().seed(*some)

    assert len(fake.channels) == 2 and workspace.ours() == []


def test_private_channel_with_our_name_is_not_used(workspace: Workspace, some: Any) -> None:
    workspace.fake.add_channel("CGENERAL", "general", private=True)
    with pytest.raises(SeedError, match="public or private as in our data"):
        workspace.seeder().seed(*some)

    workspace.fake.channels["CGENERAL"].members = {PERSON}  # Not even visible.
    with pytest.raises(SeedError, match="cannot see"):
        workspace.seeder().seed(*some)
    assert workspace.ours() == []


def test_hidden_messages_stop_the_run(workspace: Workspace, some: Any) -> None:
    """Otherwise everything that the free plan hides would be posted again."""
    workspace.seeder().seed(*some)
    workspace.fake.hidden_before = workspace.fake.now - 10
    number = len(workspace.ours())

    with pytest.raises(SeedError, match="hides old messages"):
        workspace.seeder().seed(*some)

    assert len(workspace.ours()) == number


def test_messages_of_others_do_not_count_as_ours(workspace: Workspace, some: Any) -> None:
    saved = workspace.seeder().seed(some[0], ())
    first = some[1][0]
    [channel_id] = [name for name, c in saved.channels.items() if c.key == first.channel_id]
    name = f"{first.channel_id}:{first.ts}"
    copy = message_metadata(name, first.ts, first.author)
    workspace.fake.say(channel_id, "Made up", user=PERSON, metadata=copy)

    seeder = workspace.seeder()
    seeder.seed(*some)

    assert seeder.report.created == len(some[1])


def test_every_difference_is_named(workspace: Workspace, larkfield: Larkfield, some: Any) -> None:
    channels, messages = some
    content: Content = dataclasses.replace(
        larkfield.content, channels=channels, messages=messages, documents=()
    )
    saved = workspace.seeder().seed(channels, messages)
    [general] = [name for name, c in saved.channels.items() if c.key == "CLF001"]
    ours = [ts for ts, m in workspace.fake.channels[general].messages.items() if "metadata" in m]
    workspace.fake.edit(general, ours[0], "Something else entirely")
    workspace.fake.say(general, "A new one")

    result = compare(
        content,
        SlackSource(workspace.fake.slack(), saved).messages(),
        lambda text: len(text.split()),
        256,
    )

    text = "\n".join(result.differences)
    assert "Something else entirely" in text and "only in Slack" in text
    assert result.equal_messages == result.messages - 1
    assert result.equal_conversations == result.conversations - 1
    assert result.equal_chunks == result.chunks - 1


def test_command_saves_the_channels(
    fake: FakeSlack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], some: Any
) -> None:
    settings = SlackSettings()
    settings.slack_folder.mkdir(parents=True)
    tokens = {"seeder_bot_token": "seeder-token", "reader_bot_token": "reader-token"}
    settings.tokens_file.write_text(json.dumps(tokens))
    monkeypatch.setattr(slack_seed, "http_client", fake.client)
    monkeypatch.setattr(slack_seed, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(slack_seed, "_READ_SECONDS", 0)

    class Small:
        content = type("C", (), {"channels": some[0], "messages": some[1]})

    monkeypatch.setattr(slack_seed, "load_larkfield", lambda: Small)
    monkeypatch.setattr(slack_seed, "check_larkfield_content", lambda *_: [])

    assert slack_seed.main() == 0
    assert len(load_channels(settings.channels_file).channels) == 2
    assert slack_seed.main() == 0
    output = capsys.readouterr().out
    assert f"0 messages posted, {len(some[1])} were there already" in output
    fake.team = "Another Company"
    assert slack_seed.main() == 1
    assert "token" not in capsys.readouterr().out
