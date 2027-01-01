"""Keeps the live copy of Slack up to date.

Run with: make sync

It works in the same way as the sync of Google Drive:

- Access comes first. Every 30 seconds, and whenever Slack reports something about a channel, the
  labels of all channels are settled before any text is read.
- An event only says where to look. The message, its thread or its day is read from Slack again,
  and what is read decides. So an event may come twice, late or in the wrong order.
- A complete comparison at the start, after every new connection and every 4 minutes finds what
  was missed. What is gone leaves first, before all threads are read. A list only names what to
  look at: before something is removed, it is read directly.
- If a text has lost a part, its old version is hidden before the new one is stored.
- When everything is stored, the time of the comparison is saved, last of all.

A thread is one row of the index, and so is one day of a channel outside of threads. The rows
belong to a conversation and never to a single message, so the text of all of it is written anew.

The logs contain IDs, never a name or a text.
"""

import logging
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from itertools import count
from typing import Any

import httpx2
from psycopg import Connection

from copilot.chunking import Conversation, group_messages
from copilot.config import SlackSettings
from copilot.embeddings import Embedder
from copilot.ingest import conversation_entry, store_entries
from copilot.live import WITHHELD, Interrupt, LiveRows, Seen, go_on
from copilot.slack.api import ChannelInfo, History, Posted, Slack, SlackError
from copilot.slack.channels import SavedChannels, find_access
from copilot.slack.messages import Names, as_source_messages, in_thread, is_written
from copilot.slack.socket import Feed, Received
from copilot.slack.source import SOURCE, open_reader, read_token
from copilot.sources import SourceMessage

logger = logging.getLogger(__name__)

ACCESS_SECONDS = 30
COMPARE_SECONDS = 240  # from start to start
RETRY_SECONDS = 60  # after a comparison that failed
THREAD_SECONDS = 1.1  # between two threads, because Slack allows about 50 requests a minute
CONNECT_SECONDS = 15  # how long to wait for the first connection before comparing anyway
HISTORY_DAYS = 90  # what the free plan of Slack shows

_TRIES = 6  # for one conversation in a comparison
_LOOKS = 4  # how often to look for a change that Slack has reported but does not show yet
_MOST_LOOKS = 10  # after this many problems, a complete comparison takes over


@dataclass(frozen=True, slots=True)
class _Row:
    """What the index knows about a conversation."""

    label: str
    content_hash: str


@dataclass(frozen=True, slots=True)
class _Hint:
    """Where something has changed, as an event says."""

    channel_id: str
    ts: str
    thread_ts: str | None
    seen: Seen
    # Whether a text has gone, all of it or a part.
    takes_away: bool = False
    # What Slack should show by now: that the message is gone, or the time of its last edit.
    gone: bool = False
    edited: str | None = None
    looks: int = 0
    due: float = 0
    number: int = 0  # Events and reads are counted together, so it is clear which came first.


class _NotYetError(Exception):
    """Slack has reported a change that it does not show yet."""


class SlackSync:
    """One sync of Slack into one database. The connection needs the admin user."""

    def __init__(
        self,
        connection: Connection,
        slack: Slack,
        saved: SavedChannels,
        embedder: Embedder,
        feed: Feed | None = None,
        interrupt: Interrupt = go_on,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._live = LiveRows(connection, SOURCE)
        self._connection = connection
        self._slack = slack
        self._saved = saved
        self._embedder = embedder
        self._feed = feed
        self._interrupt = interrupt
        self._clock = clock
        self._sleep = sleep
        self._names = Names(slack)
        self._open: dict[str, tuple[ChannelInfo, str]] = {}  # with the label
        self._reported: dict[str, str] = {}
        self._hints: list[_Hint] = []
        # What has changed since the lists of a comparison were read.
        self._changed_times: set[str] = set()
        self._changed_rows: set[str] = set()
        self._told_limit = False
        self._numbers = count(1)
        # The messages that were stored since the last event was done, with the number of the read.
        self._stored: dict[tuple[str, str], tuple[int, Posted]] = {}
        self._access_due = clock()
        self._compare_due = clock()

    # Access

    def check_access(self) -> None:
        """Settle the label of every channel. No text is read before this is done."""
        noticed = Seen(None, datetime.now(UTC))
        listed = {info.id: info for info in self._slack.channels()}
        now_open: dict[str, tuple[ChannelInfo, str]] = {}
        for channel_id in self._saved.channels:
            info = listed.get(channel_id)
            access = find_access(channel_id, info, self._saved)
            if info is None or access.label is None:
                # A list alone decides nothing, so the channel is read directly.
                info = self._slack.channel(channel_id)
                access = find_access(channel_id, info, self._saved)
            self._report(channel_id, access.note, access.label is not None)
            if info is not None and access.label is not None:
                now_open[channel_id] = (info, access.label)
        for info in listed.values():
            if info.is_member and info.id not in self._saved.channels:
                self._report(info.id, find_access(info.id, info, self._saved).note)
        if not now_open:
            self._live.withhold_everything("the reader can read none of the channels")

        opened = now_open.keys() - self._open.keys()
        renamed = [
            channel_id
            for channel_id, (info, _) in now_open.items()
            if channel_id in self._open and self._open[channel_id][0].name != info.name
        ]
        self._open = now_open
        for external_id, row in self._rows().items():
            channel_id = external_id.partition(":")[0]
            if channel_id not in now_open:
                with self._connection.transaction():
                    self._live.remove(external_id, row.label, noticed)
            elif row.label not in (now_open[channel_id][1], WITHHELD):
                with self._connection.transaction():
                    self._live.relabel(external_id, row.label, now_open[channel_id][1], noticed)
        if opened or renamed:
            self._compare_due = min(self._compare_due, self._clock())
        self._access_due = self._clock() + ACCESS_SECONDS

    def _report(self, channel_id: str, note: str, searchable: bool = False) -> None:
        """Say once what is unusual about a channel."""
        if self._reported.get(channel_id, "") == note:
            return
        self._reported[channel_id] = note
        if note:
            prefix = "" if searchable else "NOT SEARCHABLE: "
            logger.warning("%schannel %s %s", prefix, channel_id, note)

    # The complete comparison

    def compare(self) -> None:
        """Bring every conversation up to date. Raises if anything could not be read."""
        started = self._live.now()
        noticed = Seen(None, datetime.now(UTC))
        next_one = self._clock() + COMPARE_SECONDS
        self.check_access()
        self._compare_due = next_one
        # The first message of each thread and everything outside of threads. What changes from
        # here on is remembered, so that nothing old can overwrite something newer.
        self._changed_times.clear()
        self._changed_rows.clear()
        histories: dict[str, History] = {}
        for channel_id in self._open:
            self._interrupt()
            histories[channel_id] = self._slack.history(channel_id)
        limited = any(history.is_limited for history in histories.values())
        rows = self._rows()
        if rows and not limited and not any(map(_shows_something, histories.values())):
            self._live.withhold_everything("the complete list of messages is empty")

        found: set[str] = set()
        singles: list[tuple[str, Conversation]] = []
        threads: list[tuple[str, str]] = []
        for channel_id, history in histories.items():
            single = [message for message in history.messages if not in_thread(message)]
            singles += [(channel_id, c) for c in self._conversations(channel_id, single)]
            threads += [
                (channel_id, message.ts)
                for message in history.messages
                if in_thread(message) and not message.is_reply
            ]
        found |= {conversation.external_id for _, conversation in singles}
        found |= {f"{channel_id}:{root}" for channel_id, root in threads}

        # What is gone comes first, because reading all threads takes minutes.
        removed = 0
        for external_id in rows.keys() - found:
            channel_id, _, name = external_id.partition(":")
            due = self._clock() + THREAD_SECONDS
            if "-" in name:
                day = date.fromisoformat(name)
                self._read_patiently(channel_id, partial(self._read_day, channel_id, day, []))
            else:
                self._read_patiently(channel_id, partial(self._read_thread, channel_id, name))
            removed += self._row(external_id) is None
            self._work_until(due)
        # Then days that have lost a message or a part of one, and then everything new.
        singles.sort(key=lambda item: not self._loses_text(item[1].external_id, item[1]))
        for channel_id, conversation in singles:
            # The first run takes minutes, and access and events cannot wait that long.
            self._work_until(self._clock())
            if channel_id not in self._open:
                continue  # It was closed in the meantime, and its rows are gone.
            external_id = conversation.external_id
            times = [message.ts for message in conversation.messages]
            changed = not self._changed_times.isdisjoint(times)
            changed = changed or external_id in self._changed_rows
            if changed or self._loses_text(external_id, conversation):
                # Not on the word of a list.
                day = date.fromisoformat(external_id.partition(":")[2])
                self._read_patiently(channel_id, partial(self._read_day, channel_id, day, times))
            else:
                self._settle(external_id, conversation, noticed)
        for channel_id, root in threads:
            due = self._clock() + THREAD_SECONDS
            self._read_patiently(channel_id, partial(self._read_thread, channel_id, root))
            self._work_until(due)

        if limited and (removed or not self._told_limit):
            self._told_limit = True
            logger.warning(
                "Slack hides messages that are older than %d days, because of the free plan. "
                "They leave the live copy too: %d conversations this time",
                *(HISTORY_DAYS, removed),
            )
        # A round without any error. Every label, every removal and every text is settled.
        self._live.save_checked(started)
        self._live.save_compared(started)

    def _read_patiently(self, channel_id: str, read: Callable[[Seen, Slack], None]) -> None:
        """Read one conversation for a comparison. A rate limit does not hold up the events."""
        noticed = Seen(None, datetime.now(UTC))
        for attempt in range(1, _TRIES + 1):
            if channel_id not in self._open:
                return  # It was closed in the meantime, and its rows are gone.
            try:
                return read(noticed, self._slack.impatient())
            except SlackError as error:
                if not error.is_temporary or attempt == _TRIES:
                    raise
                wait = max(error.retry_after, 2.0 ** (attempt - 1))
                logger.warning("%s, next try in %.0f seconds", error, wait)
            self._work_until(self._clock() + wait)

    # Events

    def note(self, received: Received) -> None:
        """Remember where to look. Nothing in an event is stored."""
        event = received.event
        if event is None:
            # A new connection. Something may have happened before it was made.
            self._access_due = self._compare_due = self._clock()
            return
        if event.get("type") != "message":
            self._access_due = self._clock()
            return
        hint = _read_event(event, received.at)
        if hint is None:
            logger.warning("An event could not be understood, comparing everything")
            self._compare_due = self._clock()
        elif hint.channel_id in self._open:
            self._changed_times |= {hint.ts, hint.thread_ts or hint.ts}
            self._hints.append(replace(hint, due=self._clock(), number=next(self._numbers)))
        elif hint.channel_id not in self._saved.channels:
            kind = event.get("channel_type")
            direct = kind in ("im", "mpim")
            note = "is a direct message" if direct else "is not in the list of channels"
            self._report(hint.channel_id, note)

    def follow_hints(self) -> None:
        """Look at every place where something has changed. New texts wait for all removals."""
        while self._clock() < self._access_due:
            due = [hint for hint in self._hints if hint.due <= self._clock()]
            if not due:
                break
            hint = min(due, key=lambda h: (not h.gone, not h.takes_away, h.due, h.number))
            self._hints.remove(hint)
            try:
                self._interrupt()
                if hint.channel_id in self._open and not self._is_done(hint):
                    self._follow(hint)
            except (SlackError, _NotYetError) as error:
                if isinstance(error, SlackError) and (
                    error.means_no_access or error.means_channel_gone
                ):
                    self._hints.append(hint)
                    raise
                # The new text cannot be read at once, so the old one goes first.
                if hint.takes_away:
                    self._hide(hint)
                if hint.looks >= _MOST_LOOKS:
                    logger.error("An event could not be followed, comparing everything instead")
                    self._compare_due = self._clock()
                    continue
                wait = max(min(2.0**hint.looks, 60), getattr(error, "retry_after", 0.0))
                self._hints.append(replace(hint, looks=hint.looks + 1, due=self._clock() + wait))
            except BaseException:
                self._hints.append(hint)
                raise
            self._take_events(0)  # A removal may have come in.
        if not self._hints:
            self._stored.clear()

    def _is_done(self, hint: _Hint) -> bool:
        """Whether another event has already led to the state that this one reports.

        Many messages at once are mostly in one conversation, and reading it once is enough.
        """
        number, shown = self._stored.get((hint.channel_id, hint.ts), (0, None))
        return not hint.gone and number > hint.number and not _is_behind(hint, shown)

    def _follow(self, hint: _Hint) -> None:
        """Read again whatever contains the message, and whatever it belongs to now."""
        slack = self._slack.impatient()
        channel_id = hint.channel_id
        roots, days = set(), set()
        for external_id in self._stored_with(hint):
            name = external_id.partition(":")[2]
            if "-" in name:
                days.add(date.fromisoformat(name))
            else:
                roots.add(name)
        if hint.thread_ts is not None:
            roots.add(hint.thread_ts)
        shown = None
        if hint.thread_ts in (None, hint.ts):
            for message in slack.history(channel_id, hint.ts, hint.ts).messages:
                shown = message if message.ts == hint.ts else shown
            if shown is not None and in_thread(shown):
                roots.add(shown.ts)
        else:
            for message in slack.thread(channel_id, str(hint.thread_ts)) or ():
                shown = message if message.ts == hint.ts else shown
        if hint.looks < _LOOKS and _is_behind(hint, shown):
            raise _NotYetError
        for conversation in self._conversations(channel_id, [shown] if shown else []):
            if not conversation.is_thread:
                days.add(conversation.messages[0].created_at.date())
        self._changed_rows |= {f"{channel_id}:{name}" for name in (*roots, *map(str, days))}
        for root in sorted(roots):
            self._read_thread(channel_id, root, hint.seen, slack)
        for day in sorted(days):
            self._read_day(channel_id, day, [hint.ts], hint.seen, slack)

    def _hide(self, hint: _Hint) -> None:
        for external_id in self._stored_with(hint, roots=False):
            with self._connection.transaction():
                row = self._row(external_id)
                if row is not None and row.label != WITHHELD:
                    self._live.relabel(external_id, row.label, WITHHELD, hint.seen)

    def _stored_with(self, hint: _Hint, roots: bool = True) -> list[str]:
        """The conversations of the index that contain the message or the start of its thread."""
        wanted = {hint.ts} | ({hint.thread_ts} if roots and hint.thread_ts else set())
        found = self._connection.execute(
            """
            SELECT DISTINCT c.document_id
            FROM kb.chunks c JOIN kb.documents d ON d.external_id = c.document_id
            WHERE d.source = %s AND starts_with(d.external_id, %s)
              AND c.message_timestamps && %s::text[]
            """,
            (SOURCE, f"{hint.channel_id}:", sorted(wanted)),
        )
        return [external_id for (external_id,) in found]

    # Conversations

    def _read_thread(
        self, channel_id: str, root: str, seen: Seen, slack: Slack | None = None
    ) -> None:
        slack = slack or self._slack
        number = next(self._numbers)
        posted = slack.thread(channel_id, root) or ()
        external_id = f"{channel_id}:{root}"
        conversations = self._conversations(channel_id, posted)
        thread = next((c for c in conversations if c.external_id == external_id), None)
        self._settle(external_id, thread, seen)
        self._note_stored(channel_id, thread, posted, number)
        for conversation in conversations:
            if not conversation.is_thread:
                # The last reply is gone, so the first message belongs to its day again.
                day = conversation.messages[0].created_at.date()
                self._read_day(channel_id, day, [root], seen, slack)

    def _read_day(
        self,
        channel_id: str,
        day: date,
        around: list[str],
        seen: Seen,
        slack: Slack | None = None,
    ) -> None:
        """Read everything that belongs to one day of a channel outside of threads.

        The messages of make slack-seed belong to the day on which they were first written,
        and Slack knows them under the time when they were posted. So two spans are read: the
        day itself, and the span of what is stored for it.
        """
        slack = slack or self._slack
        external_id = f"{channel_id}:{day.isoformat()}"
        start = datetime(day.year, day.month, day.day, tzinfo=UTC)
        spans = [(f"{start.timestamp():.6f}", f"{(start + timedelta(days=1)).timestamp():.6f}")]
        times = sorted({*self._stored_times(external_id), *around}, key=float)
        if times:
            spans.append((times[0], times[-1]))
        number = next(self._numbers)
        posted: dict[str, Posted] = {}
        for oldest, latest in spans:
            history = slack.history(channel_id, oldest, latest)
            posted |= {m.ts: m for m in history.messages if not in_thread(m)}
        conversations = self._conversations(channel_id, posted.values())
        found = next((c for c in conversations if c.external_id == external_id), None)
        self._settle(external_id, found, seen)
        self._note_stored(channel_id, found, posted.values(), number)

    def _note_stored(
        self,
        channel_id: str,
        conversation: Conversation | None,
        posted: Iterable[Posted],
        number: int,
    ) -> None:
        if conversation is not None:
            stored = {message.ts for message in conversation.messages}
            self._stored |= {(channel_id, m.ts): (number, m) for m in posted if m.ts in stored}

    def _conversations(self, channel_id: str, posted: Iterable[Posted]) -> list[Conversation]:
        info, label = self._open[channel_id]
        messages: list[SourceMessage] = as_source_messages(
            posted,
            channel_id=channel_id,
            channel_name=info.name,
            label=label,
            seeder_bot=self._saved.seeder_bot,
            names=self._names,
        )
        return group_messages(messages)

    # The index

    def _settle(self, external_id: str, conversation: Conversation | None, seen: Seen) -> None:
        """Make the row equal to what was just read from Slack. None if nothing is left."""
        channel_id = external_id.partition(":")[0]
        if channel_id not in self._open:
            return
        label = self._open[channel_id][1]
        row = self._row(external_id)
        if conversation is None:
            if row is not None:
                with self._connection.transaction():
                    self._live.remove(external_id, row.label, seen)
            return
        entry = conversation_entry(conversation, label)
        if row is not None and row.content_hash == entry.content_hash(self._embedder):
            if row.label != label:
                with self._connection.transaction():
                    self._live.relabel(external_id, row.label, label, seen)
            return
        searchable = row is not None and row.label != WITHHELD
        if row is not None and searchable and self._loses_text(external_id, conversation):
            # The new version needs a moment, and it could fail.
            with self._connection.transaction():
                self._live.relabel(external_id, row.label, WITHHELD, seen)
        with self._connection.transaction():
            store_entries(self._connection, [entry], self._embedder, SOURCE)
            action, old = ("added", None) if row is None else ("edited", row.label)
            self._live.record(action, external_id, old, label, seen)

    def _loses_text(self, external_id: str, conversation: Conversation) -> bool:
        """Whether something that is stored does not appear in the new version."""
        lines = "\n".join(f"{m.author}: {m.text}" for m in conversation.messages)
        stored = self._connection.execute(
            "SELECT text FROM kb.chunks WHERE document_id = %s", (external_id,)
        )
        return any(text not in lines for (text,) in stored)

    def _stored_times(self, external_id: str) -> list[str]:
        rows = self._connection.execute(
            "SELECT unnest(message_timestamps) FROM kb.chunks WHERE document_id = %s",
            (external_id,),
        )
        return [ts for (ts,) in rows]

    def _rows(self) -> dict[str, _Row]:
        rows = self._connection.execute(
            "SELECT external_id, label, content_hash FROM kb.documents WHERE source = %s", (SOURCE,)
        )
        return {external_id: _Row(*values) for external_id, *values in rows}

    def _row(self, external_id: str) -> _Row | None:
        row = self._connection.execute(
            "SELECT label, content_hash FROM kb.documents WHERE external_id = %s AND source = %s",
            (external_id, SOURCE),
        ).fetchone()
        return _Row(*row) if row else None

    # The loop

    def _work_until(self, moment: float) -> None:
        """Follow events and keep an eye on the access, at least once and until this time."""
        while True:
            self._interrupt()
            self._take_events(max(moment - self._clock(), 0))
            if self._clock() >= self._access_due:
                self.check_access()
            self.follow_hints()
            if self._clock() >= moment:
                return

    def _take_events(self, timeout: float) -> None:
        """Wait for an event, but not longer than this and not longer than the next task."""
        due = [self._access_due, *(hint.due for hint in self._hints)]
        timeout = min(timeout, max(min(due) - self._clock(), 0), 1.0)
        if self._feed is None:
            self._sleep(timeout)
            return
        received = self._feed.next(timeout)
        while received is not None:
            self.note(received)
            received = self._feed.next(0)

    def step(self) -> None:
        """One round: what is due now, or else a short wait for the next event."""
        try:
            if self._clock() >= self._compare_due:
                before = time.monotonic()
                try:
                    self.compare()
                except SlackError:
                    self._compare_due = self._clock() + RETRY_SECONDS
                    raise
                seconds = time.monotonic() - before
                logger.info("Compared everything in Slack in %.0f seconds", seconds)
            self._work_until(self._clock() + 1.0)
        except SlackError as error:
            if error.means_no_access:
                self._live.withhold_everything(f"the reader has lost its access, {error}")
            logger.error("Slack: %s. It is tried again, nothing was removed", error)
            # The channel may have been closed, and that has to be settled before anything else.
            self._access_due = self._clock() + (0 if error.means_channel_gone else 5)
            self._sleep(1.0)


def _read_event(event: Mapping[str, Any], at: datetime) -> _Hint | None:
    """Slack puts the ID of a changed or deleted message into another field each time."""
    subtype = event.get("subtype")
    message: Any = event
    ts: Any = event.get("ts")
    if subtype in ("message_changed", "message_replied"):
        message = event.get("message")
        ts = message.get("ts") if isinstance(message, dict) else None
    elif subtype == "message_deleted":
        message = event.get("previous_message") or {}
        ts = event.get("deleted_ts")
    channel_id = event.get("channel")
    if not isinstance(message, dict) or not isinstance(channel_id, str):
        return None
    thread_ts, edited = message.get("thread_ts"), message.get("edited")
    # A first message that is deleted while it has replies is reported as a change of its place.
    gone = subtype == "message_deleted" or message.get("subtype") == "tombstone"
    try:
        float(ts)
        float(thread_ts or 0)
        happened = datetime.fromtimestamp(float(event.get("event_ts") or event["ts"]), UTC)
    except (TypeError, ValueError, KeyError, OverflowError):
        return None
    return _Hint(
        channel_id=channel_id,
        ts=ts,
        thread_ts=thread_ts,
        seen=Seen(happened, at),
        takes_away=subtype in ("message_changed", "message_deleted"),
        gone=gone,
        edited=edited.get("ts") if isinstance(edited, dict) else None,
    )


def _shows_something(history: History) -> bool:
    return any(is_written(message) or in_thread(message) for message in history.messages)


def _is_behind(hint: _Hint, shown: Posted | None) -> bool:
    if hint.gone:
        return shown is not None and shown.subtype != "tombstone"
    if hint.edited is not None and shown is not None:
        return float(shown.edited or 0) < float(hint.edited)
    return shown is None


def follow(
    connection: Connection,
    http: httpx2.Client,
    settings: SlackSettings,
    embedder: Embedder,
    wait: Callable[[float], None],
) -> None:
    """Keep the rows of Slack up to date. wait sleeps, and raises StoppedError to stop."""
    slack, saved = open_reader(settings, http, wait)
    app = Slack(http, read_token(settings, "reader_app_token"), wait, tries=1)
    with Feed(app.open_socket) as feed:
        sync = SlackSync(
            connection, slack, saved, embedder, feed, interrupt=lambda: wait(0), sleep=wait
        )
        # Once the connection stands, nothing can happen between it and the first comparison.
        for _ in range(CONNECT_SECONDS):
            if (received := feed.next(0)) is not None:
                sync.note(received)
                break
            wait(1)
        logger.info("Syncing Slack")
        while True:
            sync.step()
