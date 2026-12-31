"""Slack as a source of messages."""

import logging
import time
from collections.abc import Callable, Iterator
from functools import cache
from typing import Final

import httpx2

from copilot.config import SlackSettings
from copilot.drive.tokens import read_json, text_field
from copilot.slack.api import Slack
from copilot.slack.channels import ChannelError, SavedChannels, find_access, load_channels
from copilot.slack.messages import as_source_messages, in_thread
from copilot.sources import SourceDocument, SourceMessage

logger = logging.getLogger(__name__)

SOURCE: Final = "slack"  # The name of this source in the index.


class SlackSource:
    """Reads every message of every channel that has a label."""

    def __init__(
        self,
        slack: Slack,
        saved: SavedChannels,
        pace: Callable[[], None] = lambda: None,
    ) -> None:
        self._slack = slack
        self._saved = saved
        self._pace = pace  # called before each thread, to stay within the rate limit

    def documents(self) -> Iterator[SourceDocument]:
        return iter(())

    def messages(self) -> Iterator[SourceMessage]:
        user_name = cache(self._slack.user_name)
        for channel_id in self._saved.channels:
            info = self._slack.channel(channel_id)
            access = find_access(channel_id, info, self._saved)
            if info is None or access.label is None:
                logger.warning("SKIPPED: channel %s %s", channel_id, access.note)
                continue
            top = self._slack.history(channel_id).messages
            messages = [message for message in top if not in_thread(message)]
            for root in top:
                if in_thread(root) and not root.is_reply:
                    self._pace()
                    messages += self._slack.thread(channel_id, root.ts) or ()
            yield from as_source_messages(
                messages,
                channel_id=channel_id,
                channel_name=info.name,
                label=access.label,
                seeder_bot=self._saved.seeder_bot,
                user_name=user_name,
            )


def read_token(settings: SlackSettings, name: str) -> str:
    return text_field(read_json(settings.tokens_file), name, settings.tokens_file)


def open_reader(
    settings: SlackSettings, http: httpx2.Client, sleep: Callable[[float], None] = time.sleep
) -> tuple[Slack, SavedChannels]:
    """Slack as the reader sees it, and the channels with their labels."""
    saved = load_channels(settings.channels_file)
    slack = Slack(http, read_token(settings, "reader_bot_token"), sleep)
    if slack.identity().team_id != saved.team_id:
        raise ChannelError("the reader belongs to another workspace than the saved channels")
    return slack, saved
