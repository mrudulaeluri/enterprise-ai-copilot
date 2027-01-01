"""Fill a new Slack workspace with Larkfield's channels and messages.

Run with: make slack-seed

It posts as one app under the names of the made-up employees. Slack sets its own time, so the
original time, the author and our ID of each message go into its metadata. A second run finds
the messages by this ID and only posts what is missing. Nothing is ever changed or deleted.

The access label of a channel and the recorded facts of a message stay out of Slack.
"""

import logging
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from copilot.config import SlackSettings
from copilot.drive.source import http_client
from copilot.drive.tokens import SignInError
from copilot.log_ids import log_without_ids
from copilot.permissions import load_permissions
from copilot.slack.api import ChannelInfo, History, Identity, Posted, Slack, SlackError
from copilot.slack.channels import (
    ChannelError,
    SavedChannel,
    SavedChannels,
    load_channels,
    save_channels,
)
from copilot.slack.messages import escape, in_thread, is_written, message_id, message_metadata
from copilot.slack.source import read_token
from larkfield.content import Channel, Message
from larkfield.load import check_larkfield_content, load_larkfield

logger = logging.getLogger(__name__)

WORKSPACE: Final = "Larkfield Logistics"
PAUSE_SECONDS = 1.1  # between two messages, because Slack allows about one per second
_READ_SECONDS = 1.2  # between two threads
_WAITS = (3, 5, 10, 20, 40)  # seconds, after a request without a clear answer


class SeedError(Exception):
    """Something in Slack is not as expected, so this program does not go on."""


@dataclass(slots=True)
class SeedReport:
    channels: int = 0
    created: int = 0
    existing: int = 0


def our_id(message: Message) -> str:
    return f"{message.channel_id}:{message.ts}"


def check_workspace(seeder: Identity, reader: Identity) -> None:
    """Before anything is written."""
    if seeder.team != WORKSPACE or reader.team != WORKSPACE:
        raise SeedError(f'the apps are not in a workspace named "{WORKSPACE}"')
    if seeder.team_id != reader.team_id:
        raise SeedError("the two apps are in different workspaces")
    if seeder.user_id == reader.user_id:
        raise SeedError("the seeder and the reader are the same app")


class Seeder:
    def __init__(
        self,
        slack: Slack,
        seeder: Identity,
        reader: Identity,
        save: Callable[[SavedChannels], None],
        saved: SavedChannels | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        check_workspace(seeder, reader)
        if saved is not None and saved.team_id != seeder.team_id:
            raise SeedError("the saved channels belong to another workspace")
        self._slack = slack
        self._me = seeder
        self._reader = reader
        self._save = save
        self._saved = saved
        self._sleep = sleep
        self.report = SeedReport()

    def seed(self, channels: tuple[Channel, ...], messages: tuple[Message, ...]) -> SavedChannels:
        """Create what is missing, in the order in which it was written."""
        ids = self._prepare(channels)
        saved = SavedChannels(
            self._me.team_id,
            self._me.bot_id,
            {ids[c.id]: SavedChannel(c.label, c.is_private, c.id) for c in channels},
        )
        # Before the first message, so that a later run knows these channels.
        self._save(saved)
        posted: dict[str, str] = {}
        for channel in channels:
            posted |= self._find_posted(ids[channel.id])
        for number, message in enumerate(messages, 1):
            if our_id(message) in posted:
                self.report.existing += 1
            else:
                posted[our_id(message)] = self._post(message, ids[message.channel_id], posted)
                self.report.created += 1
                self._sleep(PAUSE_SECONDS)
            if number % 100 == 0:
                logger.info("%d of %d messages are in Slack", number, len(messages))
        return saved

    # Channels

    def _prepare(self, channels: tuple[Channel, ...]) -> dict[str, str]:
        listed = {info.name: info for info in self._slack.channels()}
        known = {c.key: name for name, c in self._saved.channels.items()} if self._saved else {}
        # Look at all of them before the first one is created.
        found = {channel.id: self._find(channel, known, listed) for channel in channels}
        ids = {}
        for channel in channels:
            info = found[channel.id]
            if info is None:
                try:
                    info = self._slack.create_channel(channel.name, private=channel.is_private)
                except SlackError as error:
                    if error.reason != "name_taken":
                        raise
                    raise SeedError(
                        f"the name of channel {channel.id} is taken by a channel that this app "
                        "cannot see"
                    ) from None
                self.report.channels += 1
            if not info.is_member:
                self._slack.join(info.id)
            if info.topic != escape(channel.topic):
                self._slack.set_topic(info.id, channel.topic)
            self._slack.invite(info.id, self._reader.user_id)
            ids[channel.id] = info.id
        return ids

    def _find(
        self, channel: Channel, known: dict[str, str], listed: dict[str, ChannelInfo]
    ) -> ChannelInfo | None:
        """The channel of an earlier run, or a default one that may be used, or None."""
        if channel.id in known:
            info = self._slack.channel(known[channel.id])
            if info is None:
                raise SeedError(f"channel {channel.id} of an earlier run is gone")
        else:
            info = listed.get(channel.name)
            if info is None:
                return None
        problem = ""
        if info.is_private != channel.is_private:
            problem = "is not public or private as in our data"
        elif info.is_shared or info.is_archived:
            problem = "is shared or archived"
        elif channel.id not in known and info.creator != self._me.user_id:
            if channel.is_private:
                problem = "belongs to somebody else"
            elif not info.is_member:
                self._slack.join(info.id)
            if not problem and self._has_message_of_a_person(info.id):
                problem = "holds a message that a person has written"
        if problem:
            raise SeedError(f"the channel that has the name of channel {channel.id} {problem}")
        return info

    def _has_message_of_a_person(self, channel_id: str) -> bool:
        history = self._slack.history(channel_id)
        self._require_all(history)
        return any(is_written(message) and not message.bot_id for message in history.messages)

    # Messages

    def _find_posted(self, channel_id: str) -> dict[str, str]:
        """Our ID of every message that is there already, with its time in Slack."""
        history = self._slack.history(channel_id)
        self._require_all(history)
        found = list(history.messages)
        for message in history.messages:
            if in_thread(message) and not message.is_reply:
                found += self._slack.thread(channel_id, message.ts) or ()
                self._sleep(_READ_SECONDS)
        return self._ids(found)

    def _ids(self, messages: list[Posted]) -> dict[str, str]:
        ids: dict[str, str] = {}
        for message in sorted(messages, key=lambda m: float(m.ts)):
            name = message_id(message, self._me.bot_id)
            if name is not None and ids.setdefault(name, message.ts) != message.ts:
                raise SeedError("a message is there twice")
        return ids

    def _require_all(self, history: History) -> None:
        if history.is_limited:
            raise SeedError(
                "Slack hides old messages of this workspace, so nobody can tell what is missing. "
                "Use a new workspace"
            )

    def _post(self, message: Message, channel_id: str, posted: dict[str, str]) -> str:
        root = posted[f"{message.channel_id}:{message.thread_ts}"] if message.is_reply else None
        metadata = message_metadata(our_id(message), message.ts, message.author)
        for wait in (*_WAITS, None):
            try:
                return self._slack.post(
                    channel_id,
                    escape(message.content.text),
                    author=message.author,
                    thread_ts=root,
                    metadata=metadata,
                )
            except SlackError as error:
                if error.reason == "message_limit_exceeded":
                    raise SeedError(
                        "Slack does not accept more messages from this workspace for now "
                        "(message_limit_exceeded)"
                    ) from None
                if not error.may_have_worked or wait is None:
                    raise
                # It may be there already. Look for it before trying again.
                logger.warning("%s, looking for the message in %d seconds", error, wait)
            self._sleep(wait)
            if root is None:
                recent = list(self._slack.history(channel_id).messages)
            else:
                recent = list(self._slack.thread(channel_id, root) or ())
            if (ts := self._ids(recent).get(our_id(message))) is not None:
                return ts
        raise AssertionError("unreachable")


def main() -> int:
    settings = SlackSettings()
    log_without_ids(logging.INFO, "%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    larkfield = load_larkfield()
    if check_larkfield_content(larkfield, load_permissions()):
        print("The messages have problems, run: uv run python -m larkfield.check")
        return 1
    file = settings.channels_file
    try:
        with http_client() as http:
            slack = Slack(http, read_token(settings, "seeder_bot_token"))
            # The only use of the reader's token: to see which workspace it belongs to.
            reader = Slack(http, read_token(settings, "reader_bot_token")).identity()
            seeder = Seeder(
                slack,
                slack.identity(),
                reader,
                save=lambda saved: save_channels(file, saved),
                saved=load_channels(file) if file.exists() else None,
            )
            seeder.seed(larkfield.content.channels, larkfield.content.messages)
    except (ChannelError, SeedError, SignInError, SlackError) as error:
        print(f"Stopped: {error}")
        print("Nothing is posted twice if you run the command again.")
        return 1
    report = seeder.report
    print(f"{report.channels} channels created")
    print(f"{report.created} messages posted, {report.existing} were there already")
    print(f"The channel IDs are in {file.name}, next to the tokens")
    return 0


if __name__ == "__main__":
    sys.exit(main())
