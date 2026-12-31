"""The access label of a Slack channel, which every message in it shares.

The label comes from the saved ID of the channel, and from nothing else. Its name, its topic and
the messages in it change nothing.
"""

from dataclasses import dataclass
from pathlib import Path

from copilot.drive.tokens import read_json, write_private
from copilot.permissions import load_permissions
from copilot.slack.api import ChannelInfo


class ChannelError(ValueError):
    """The file with the channel IDs is missing or cannot be right."""


@dataclass(frozen=True, slots=True)
class SavedChannel:
    label: str
    is_private: bool  # as in our data, whatever Slack says today
    key: str  # the ID of the channel in our data, so that a new name in Slack does not matter


@dataclass(frozen=True, slots=True)
class SavedChannels:
    team_id: str
    # Only this bot may say in the metadata when a message was written and by whom.
    seeder_bot: str
    channels: dict[str, SavedChannel]  # by the ID in Slack

    def __post_init__(self) -> None:
        known = load_permissions().labels
        if not self.team_id or not self.seeder_bot or not self.channels or "" in self.channels:
            raise ChannelError("the workspace, the seeder or the channels are missing")
        if not {channel.label for channel in self.channels.values()} <= set(known):
            raise ChannelError("a channel has a label that no rule knows")
        if len({channel.key for channel in self.channels.values()}) != len(self.channels):
            raise ChannelError("two channels stand for the same one")


@dataclass(frozen=True, slots=True)
class Access:
    """label is None if nobody may find the messages. note says why, or what is unusual."""

    label: str | None
    note: str = ""


def find_access(channel_id: str, info: ChannelInfo | None, saved: SavedChannels) -> Access:
    """Whatever is not clear means no label."""
    channel = saved.channels.get(channel_id)
    if info is not None and info.is_direct:
        return Access(None, "is a direct message")
    if channel is None:
        return Access(None, "is not in the list of channels")
    if info is None or info.id != channel_id:
        return Access(None, "does not exist or is hidden from the reader")
    if info.is_shared:
        return Access(None, "is shared with another organization")
    if not info.is_member:
        return Access(None, "does not have the reader as a member")
    if info.is_private and not channel.is_private:
        return Access(None, "was public and is private now")
    if channel.is_private and not info.is_private:
        return Access(channel.label, "was private and is public now, it keeps its label")
    return Access(channel.label)


def load_channels(path: Path) -> SavedChannels:
    if not path.exists():
        raise ChannelError(f"{path.name} is missing, run: make slack-seed")
    content = read_json(path)
    try:
        listed = content["channels"]
        channels = {
            str(item["id"]): SavedChannel(str(item["label"]), item["private"], str(item["key"]))
            for item in listed
        }
        saved = SavedChannels(str(content["team"]), str(content["seeder_bot"]), channels)
    except (KeyError, TypeError):
        raise ChannelError(f"{path.name} is not a list of channels") from None
    if len(channels) != len(listed):
        raise ChannelError(f"{path.name} has a channel twice")
    if not all(isinstance(channel.is_private, bool) for channel in channels.values()):
        raise ChannelError(f"{path.name} does not say which channels are private")
    return saved


def save_channels(path: Path, saved: SavedChannels) -> None:
    listed = [
        {"id": name, "label": channel.label, "private": channel.is_private, "key": channel.key}
        for name, channel in saved.channels.items()
    ]
    write_private(path, {"team": saved.team_id, "seeder_bot": saved.seeder_bot, "channels": listed})
