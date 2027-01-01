"""Times how long a change in Google Drive or Slack takes until search shows it.

Run with: make sync-timing (needs "make up", the credentials, and no other sync)

docs/sync-timing.md has the plan and the results. Everything happens on test files and test
messages of its own, which carry a sign, so that --clean finds them again after a crash. At the end
all of them are in the trash or deleted. The result file has kinds and times, and no ID, name or
text.
"""

import argparse
import asyncio
import json
import logging
import random
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx2
from psycopg import Connection

from copilot.config import DriveSettings, MigrationSettings, Settings, SlackSettings
from copilot.database import connect_as_admin, create_pool
from copilot.drive.api import DOCUMENT, FOLDER, Drive
from copilot.drive.folders import load_top_folders
from copilot.drive.source import AUTHOR, http_client
from copilot.drive.tokens import UploaderTokens
from copilot.embeddings import E5Embedder, Embedder
from copilot.live import prepare_database
from copilot.log_ids import log_without_ids
from copilot.permissions import load_permissions
from copilot.search import search
from copilot.slack.api import Slack
from copilot.slack.channels import load_channels
from copilot.slack.source import read_token
from evaluation.sync_watch import MARK, Expected, Try, View, Watcher, measure, stopwatch, summarize

RESULTS = Path(__file__).parent / "results"
RULES = load_permissions()
EVERYTHING = 100_000  # more results than there are chunks
NOBODY: frozenset[str] = frozenset()
STALE_SECONDS = 900.0

# How the test files and messages are found again.
SIGN = "timing_test"
METADATA = {"event_type": SIGN, "event_payload": {"test": "yes"}}
SOURCES = ("drive", "slack")
CLOSED = "to a more restricted folder"
OPENED = "to a less restricted folder"


@dataclass(frozen=True, slots=True)
class Amounts:
    """How much is done of everything. The plan in docs/sync-timing.md has the official ones."""

    lives: int = 10  # files that go through all six changes
    folders: int = 3
    messages: int = 20
    longest_pause: float = 75.0  # between two changes of one lane, at random
    stops: int = 3
    burst: int = 5  # one part of the burst, see _burst
    lost: int = 5  # half of the deletions that no event reports
    silence: bool = True


SMALL = Amounts(lives=1, folders=1, messages=1, longest_pause=5, stops=1, burst=1, lost=1)


def readers(label: str) -> frozenset[str]:
    return frozenset(role for role in RULES.roles if RULES.can_read(role, label))


def mark() -> str:
    return f"zq{secrets.token_hex(6)}"


class OneQuestion:
    """Embeds the question once, so that the search does not take the processor from the sync."""

    def __init__(self, embedder: Embedder, question: str) -> None:
        self.question, self.model, self.max_tokens = question, embedder.model, embedder.max_tokens
        self._vector = embedder.embed_question(question)
        self.count_tokens, self.embed = embedder.count_tokens, embedder.embed

    def embed_question(self, question: str) -> list[float]:
        assert question == self.question  # noqa: S101
        return self._vector


# The two sources, as the apps that may write


@dataclass(slots=True)
class OwnFile:
    id: str
    folder: str  # the ID
    text: str  # the mark in the text
    title: str  # the mark in the title


class Files:
    def __init__(self, drive: Drive, tops: dict[str, str]) -> None:
        self.drive = drive
        self.tops = tops  # the ID of the top folder of each label
        self.names: dict[str, str] = {}

    def read_names(self) -> None:
        for label, folder_id in self.tops.items():
            folder = self.drive.get(folder_id)
            assert folder is not None  # noqa: S101
            self.names[label] = folder.name

    def folder(self, label: str) -> tuple[str, str]:
        name = f"Timing {secrets.token_hex(3)}"
        made = self.drive.create(
            {
                "name": name,
                "mimeType": FOLDER,
                "parents": [self.tops[label]],
                "properties": {SIGN: "yes"},
            }
        )
        return made.id, name

    def create(self, file: OwnFile) -> None:
        made = self.drive.create(
            {
                "name": f"Timing test {file.title}",
                "mimeType": DOCUMENT,
                "parents": [file.folder],
                "properties": {SIGN: "yes", AUTHOR: "Timing Test"},
            },
            self._markdown(file.text),
        )
        file.id = made.id

    def edit(self, file: OwnFile, text: str) -> None:
        self.drive.update(file.id, {}, self._markdown(text))
        file.text = text

    def rename(self, file: OwnFile, title: str) -> None:
        self.drive.update(file.id, {"name": f"Timing test {title}"})
        file.title = title

    def move(self, item_id: str, old: str, new: str) -> None:
        self.drive.update(item_id, {}, move=(old, new))

    def trash(self, item_id: str) -> None:
        self.drive.update(item_id, {"trashed": True})

    @staticmethod
    def _markdown(text: str) -> str:
        return f"## Timing\n\nThis file only measures the sync. Its word is {text}.\n"

    def clean(self) -> int:
        """Move everything with the sign to the trash. The seeded documents do not have it."""
        left = [f for f in self.drive.list_files("trashed = false") if SIGN in f.properties]
        for file in left:
            self.trash(file.id)
        return len(left)


@dataclass(slots=True)
class OwnMessage:
    channel: str
    text: str
    ts: str = ""
    thread: str | None = None


class Messages:
    def __init__(self, slack: Slack, channels: dict[str, str]) -> None:
        self.slack = slack
        self.channels = channels  # the ID of the channel for each label that is used here

    def post(self, message: OwnMessage) -> None:
        message.ts = self.slack.post(
            message.channel,
            self._words(message.text),
            author="Timing Test",
            thread_ts=message.thread,
            metadata=METADATA,
        )

    def edit(self, message: OwnMessage, text: str) -> None:
        values = {
            "channel": message.channel,
            "ts": message.ts,
            "text": self._words(text),
            "metadata": METADATA,
        }
        self.slack.call("chat.update", values, post=True)
        message.text = text

    def delete(self, message: OwnMessage) -> None:
        self.slack.call("chat.delete", {"channel": message.channel, "ts": message.ts}, post=True)

    @staticmethod
    def _words(text: str) -> str:
        return f"This message only measures the sync. Its word is {text}."

    def clean(self, channel_ids: Iterable[str]) -> int:
        """Delete every message with the sign, the replies of a thread before its first one."""
        found = 0
        for channel_id in channel_ids:
            for message in self.slack.history(channel_id).messages:
                posted = [message]
                # The seeded threads are not read. None of the test messages is in one of them.
                if message.reply_count and message.metadata.get("event_type") == SIGN:
                    posted = list(self.slack.thread(channel_id, message.ts) or ())[::-1]
                for item in posted:
                    if item.metadata.get("event_type") == SIGN:
                        self.delete(OwnMessage(channel_id, "", item.ts))
                        found += 1
        return found


class SyncProcess:
    """The sync as a program of its own, with real signals."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._process: subprocess.Popen[bytes] | None = None
        self.started = 0.0  # on stopwatch()
        self.stop_seconds: list[float] = []

    def start(self, *, blind: bool = False) -> None:
        assert self._process is None  # noqa: S101
        command = [sys.executable, "-m", "evaluation.timed_sync", str(self._folder)]
        with (self._folder / "sync.log").open("ab") as log:
            self.started = stopwatch()
            self._process = subprocess.Popen(  # noqa: S603
                [*command, *(["--blind"] if blind else [])], stdout=log, stderr=log
            )

    async def stop(self) -> None:
        if self._process is None:
            return
        process, self._process = self._process, None
        begun = stopwatch()
        process.send_signal(signal.SIGTERM)
        code = await asyncio.to_thread(process.wait, 120)
        self.stop_seconds.append(stopwatch() - begun)
        if code != 0:
            raise RuntimeError(f"the sync ended with {code}")

    def lines(self, name: str) -> list[dict[str, Any]]:
        file = self._folder / f"{name}.jsonl"
        return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []

    def last_comparison(self, source: str) -> float | None:
        """When the newest one began, on time.time()."""
        started = [
            line["started"] for line in self.lines("comparisons") if line["source"] == source
        ]
        return max(started, default=None)


class Run:
    def __init__(
        self,
        watcher: Watcher,
        files: Files,
        messages: Messages,
        process: SyncProcess,
        amounts: Amounts,
        chance: random.Random,
        log: Path,
    ) -> None:
        self.watcher, self.files, self.messages = watcher, files, messages
        self.process, self.amounts, self.chance = process, amounts, chance
        self.tries: list[Try] = []
        self.unmeasured: Counter[str] = Counter()  # what was only made to be changed later
        self.stops: dict[str, Any] = {}
        self._log = log

    # One change

    async def _measure(
        self, phase: str, source: str, kind: str, expected: Expected, change: Callable[[], None]
    ) -> tuple[Try, float | None]:
        last = self.process.last_comparison(source)
        entry = Try(
            phase=phase,
            source=source,
            kind=kind,
            at=stopwatch() - self.watcher.started,
            since_comparison=None if last is None else time.time() - last,
        )
        confirmed = await measure(self.watcher, entry, expected, change)
        self.tries.append(entry)
        with self._log.open("a") as file:  # Survives a crash of this program.
            file.write(json.dumps(asdict(entry)) + "\n")
        times = " ".join(f"{group} {entry.slowest(group)}" for group in ("finds", "loses"))
        print(f"{phase}: {source}, {kind}: {times} {entry.problem}", flush=True)
        return entry, confirmed

    async def _pause(self) -> None:
        await asyncio.sleep(self.chance.uniform(5, self.amounts.longest_pause))

    async def _new_file(
        self, phase: str, label: str, folder: str | None = None, kind: str = "new file"
    ) -> OwnFile:
        file = OwnFile("", folder or self.files.tops[label], mark(), mark())
        expected = Expected(
            before=NOBODY, after=readers(label), shows=frozenset({file.text, file.title})
        )
        await self._measure(phase, "drive", kind, expected, lambda: self.files.create(file))
        return file

    async def _edit_file(self, phase: str, file: OwnFile, label: str) -> None:
        old, new = file.text, mark()
        may = readers(label)
        expected = Expected(
            before=may, after=may, shows=frozenset({new, file.title}), hides=frozenset({old})
        )
        await self._measure(
            phase, "drive", "edited text", expected, lambda: self.files.edit(file, new)
        )

    async def _rename_file(self, phase: str, file: OwnFile, label: str) -> None:
        old, new = file.title, mark()
        may = readers(label)
        expected = Expected(
            before=may, after=may, shows=frozenset({new, file.text}), hides=frozenset({old})
        )
        await self._measure(
            phase, "drive", "new title", expected, lambda: self.files.rename(file, new)
        )

    async def _move_file(self, phase: str, kind: str, file: OwnFile, old: str, new: str) -> None:
        expected = Expected(
            before=readers(old),
            after=readers(new),
            shows=frozenset({file.text, file.title}),
            place=self.files.names[new],
        )
        target = self.files.tops[new]
        await self._measure(
            phase, "drive", kind, expected, lambda: self.files.move(file.id, file.folder, target)
        )
        file.folder = target

    async def _trash_file(self, phase: str, file: OwnFile, label: str) -> tuple[Try, float | None]:
        expected = Expected(
            before=readers(label), after=NOBODY, hides=frozenset({file.text, file.title})
        )
        return await self._measure(
            phase, "drive", "trash", expected, lambda: self.files.trash(file.id)
        )

    async def _new_message(
        self, phase: str, label: str, thread: str | None = None, kind: str = "new message"
    ) -> OwnMessage:
        message = OwnMessage(self.messages.channels[label], mark(), thread=thread)
        expected = Expected(before=NOBODY, after=readers(label), shows=frozenset({message.text}))
        await self._measure(phase, "slack", kind, expected, lambda: self.messages.post(message))
        return message

    async def _edit_message(self, phase: str, message: OwnMessage, label: str) -> None:
        old, new = message.text, mark()
        may = readers(label)
        expected = Expected(before=may, after=may, shows=frozenset({new}), hides=frozenset({old}))
        await self._measure(
            phase, "slack", "edit", expected, lambda: self.messages.edit(message, new)
        )

    async def _delete_message(
        self, phase: str, message: OwnMessage, label: str, kind: str = "deletion"
    ) -> tuple[Try, float | None]:
        expected = Expected(before=readers(label), after=NOBODY, hides=frozenset({message.text}))
        return await self._measure(
            phase, "slack", kind, expected, lambda: self.messages.delete(message)
        )

    # Things that are only needed for a later change. They are counted, but not in the tables.

    async def _prepare[T](self, work: Sequence[Awaitable[T]], at_once: int = 5) -> list[T]:
        limit = asyncio.Semaphore(at_once)

        async def one(item: Awaitable[T]) -> T:
            async with limit:
                return await item

        self.unmeasured["prepared"] += len(work)
        return list(await asyncio.gather(*(one(item) for item in work)))

    # 1 and 2: single changes at random moments

    async def single_changes(self) -> None:
        lives, messages = self.amounts.lives, self.amounts.messages
        await asyncio.gather(
            self._file_lane(range(0, lives, 2)),
            self._file_lane(range(1, lives, 2)),
            self._folder_lane(),
            self._message_lane(messages - messages // 2),
            self._message_lane(messages // 2),
            self._reply_lane(messages - messages // 2),
            self._reply_lane(messages // 2),
        )

    async def _file_lane(self, numbers: range) -> None:
        ways = (("support", "finance", "general"), ("general", "security", "operations"))
        for number in numbers:
            first, closed, opened = ways[number // 2 % 2]
            await self._pause()
            file = await self._new_file("single", first)
            await self._pause()
            await self._edit_file("single", file, first)
            await self._pause()
            await self._rename_file("single", file, first)
            await self._pause()
            await self._move_file("single", CLOSED, file, first, closed)
            await self._pause()
            await self._move_file("single", OPENED, file, closed, opened)
            await self._pause()
            await self._trash_file("single", file, opened)

    async def _folder_lane(self) -> None:
        old, new = "general", "people"
        tops = self.files.tops
        for _ in range(self.amounts.folders):
            await self._pause()
            folder, name = await asyncio.to_thread(self.files.folder, old)
            files = await self._prepare(
                [self._new_file("prepared", old, folder, "new file in a folder") for _ in range(5)]
            )
            marks = frozenset(m for file in files for m in (file.text, file.title))
            await self._pause()
            expected = Expected(
                before=readers(old),
                after=readers(new),
                shows=marks,
                place=f"{self.files.names[new]}/{name}",
            )
            await self._measure(
                "single",
                "drive",
                "folder to a more restricted one",
                expected,
                lambda folder=folder: self.files.move(folder, tops[old], tops[new]),  # type: ignore[misc]
            )
            await self._pause()
            await self._measure(
                "single",
                "drive",
                "folder to trash",
                Expected(before=readers(new), after=NOBODY, hides=marks),
                lambda folder=folder: self.files.trash(folder),  # type: ignore[misc]
            )

    async def _message_lane(self, amount: int) -> None:
        for _ in range(amount):
            await self._pause()
            message = await self._new_message("single", "general")
            await self._pause()
            await self._edit_message("single", message, "general")
            await self._pause()
            await self._delete_message("single", message, "general")

    async def _reply_lane(self, amount: int) -> None:
        if not amount:
            return
        [root] = await self._prepare([self._new_message("prepared", "finance")])
        for _ in range(amount):
            await self._pause()
            reply = await self._new_message(
                "single", "finance", root.ts, "reply in a private thread"
            )
            await self._pause()
            await self._delete_message("single", reply, "finance", "reply deleted")

    # 4: many changes at once

    async def burst(self) -> None:
        """20 files and 50 messages with the official amounts. New texts are sent first."""
        n = self.amounts.burst
        files = await self._prepare(
            [self._new_file("prepared", "general") for _ in range(3 * n + 1)]
        )
        roots = await self._prepare([self._new_message("prepared", "finance") for _ in range(n)])
        messages = await self._prepare(
            [self._new_message("prepared", "general") for _ in range(5 * n)], 3
        )
        replies = await self._prepare(
            [
                self._new_message("prepared", "finance", root.ts, "reply in a private thread")
                for root in roots
            ]
        )
        await self._pause()
        phase = "burst"
        edited, moved, trashed = files[:n], files[n : 2 * n], files[2 * n :]
        await asyncio.gather(
            *(self._new_file(phase, "general") for _ in range(n - 1)),
            *(self._new_message(phase, "general") for _ in range(2 * n)),
            *(self._new_message(phase, "operations") for _ in range(2 * n)),
            *(self._edit_file(phase, file, "general") for file in edited),
            *(self._edit_message(phase, message, "general") for message in messages[: 2 * n]),
            *(self._move_file(phase, CLOSED, file, "general", "finance") for file in moved),
            *(self._trash_file(phase, file, "general") for file in trashed),
            *(self._delete_message(phase, message, "general") for message in messages[2 * n :]),
            *(self._delete_message(phase, reply, "finance", "reply deleted") for reply in replies),
        )

    # 6: a stop

    async def stop_and_start(self) -> None:
        for _ in range(self.amounts.stops):
            file, [message], [root] = await asyncio.gather(
                self._new_file("prepared", "general"),
                self._prepare([self._new_message("prepared", "general")]),
                self._prepare([self._new_message("prepared", "finance")]),
            )
            reply = await self._new_message(
                "prepared", "finance", root.ts, "reply in a private thread"
            )
            await self.process.stop()
            changes = asyncio.gather(
                self._trash_file("stop", file, "general"),
                self._delete_message("stop", message, "general"),
                self._delete_message("stop", reply, "finance", "reply deleted"),
            )
            await asyncio.sleep(self.chance.uniform(10, 60))
            self.process.start()
            started = self.process.started
            for entry, confirmed in await changes:
                entry.since_start = {
                    role: None if t is None or confirmed is None else confirmed + t - started
                    for role, t in entry.seconds.items()
                    if entry.groups[role] == "loses"
                }
            await self.both_checked()

    # 5: lost events

    async def lost_events(self) -> None:
        """Only the complete comparisons can find these changes."""
        n = self.amounts.lost
        files = await self._prepare([self._new_file("prepared", "general") for _ in range(3 * n)])
        roots = await self._prepare([self._new_message("prepared", "finance") for _ in range(n)])
        messages = await self._prepare(
            [self._new_message("prepared", "general") for _ in range(2 * n)], 3
        )
        replies = await self._prepare(
            [
                self._new_message("prepared", "finance", root.ts, "reply in a private thread")
                for root in roots
            ]
        )
        await self.process.stop()
        begun = time.time()
        self.process.start(blind=True)
        phase = "lost events"
        moved = files[2 * n : 3 * n - n // 2]
        changes: dict[str, list[Callable[[], Awaitable[Any]]]] = {
            "drive": [
                *(lambda f=f: self._trash_file(phase, f, "general") for f in files[: 2 * n]),
                *(
                    lambda f=f: self._move_file(phase, CLOSED, f, "general", "finance")
                    for f in moved
                ),
                *(
                    lambda f=f: self._edit_file(phase, f, "general")
                    for f in files[3 * n - n // 2 :]
                ),
            ],
            "slack": [
                *(lambda m=m: self._delete_message(phase, m, "general") for m in messages[:n]),
                *(
                    lambda r=r: self._delete_message(phase, r, "finance", "reply deleted")
                    for r in replies
                ),
                *(lambda m=m: self._edit_message(phase, m, "general") for m in messages[n:]),
            ],
        }
        await asyncio.gather(
            *(self._spread(source, work, begun) for source, work in changes.items())
        )

    async def _spread(
        self, source: str, work: list[Callable[[], Awaitable[Any]]], begun: float
    ) -> None:
        """One change in each equal part of the 4 minutes after the start of a comparison."""
        while len(starts := self._starts(source, begun)) < 2:
            await asyncio.sleep(1)
        self.chance.shuffle(work)
        part = 240 / len(work)
        moments = [max(starts) + part * (n + self.chance.random()) for n in range(len(work))]

        async def one(change: Callable[[], Awaitable[Any]], moment: float) -> None:
            await asyncio.sleep(max(moment - time.time(), 0))
            await change()

        await asyncio.gather(*map(one, work, moments))

    def _starts(self, source: str, after: float) -> set[float]:
        return {
            line["started"]
            for line in self.process.lines("comparisons")
            if line["source"] == source and line["started"] > after
        }

    # 6: nothing runs for more than 15 minutes

    async def silence(self, connection: Connection) -> None:
        await self.process.stop()
        stopped = stopwatch()
        checks = connection.execute(
            "SELECT source, extract(epoch FROM clock_timestamp() - checked_at)::float8"
            " FROM kb.source_checks"
        ).fetchall()
        ages: dict[str, float] = dict(checks)
        checked = {source: stopwatch() - age for source, age in ages.items()}
        found = {"drive": "documents", "slack": "conversations"}

        def visible(source: str) -> bool:
            return any(getattr(view, found[source]) for view in self.watcher.views.values())

        async def until(source: str, is_visible: bool) -> float:
            await self.watcher.wait_for(lambda: visible(source) is is_visible, 1200)
            return stopwatch()

        hidden = await asyncio.gather(*(until(source, False) for source in found))
        before = Counter(self.watcher.searches)
        results = 0
        ends = max(max(checked.values()) + STALE_SECONDS, *hidden) + 60
        while stopwatch() < ends:
            await self.watcher.next_round()
            views = self.watcher.views.values()
            results += sum(view.documents + view.conversations for view in views)
        left_out = {view.left_out for view in self.watcher.views.values()}
        self.process.start()
        back = await asyncio.gather(*(until(source, True) for source in found))
        self.stops = {
            "hidden_seconds_after_the_last_check": {
                source: moment - checked[source]
                for source, moment in zip(found, hidden, strict=True)
            },
            "hidden_seconds_after_the_stop": {
                source: moment - stopped for source, moment in zip(found, hidden, strict=True)
            },
            "searches_while_hidden": dict(self.watcher.searches - before),
            "results_while_hidden": results,
            "left_out": sorted({source for sources in left_out for source in sources}),
            "back_seconds_after_the_start": {
                source: moment - self.process.started
                for source, moment in zip(found, back, strict=True)
            },
        }
        print(f"silence: {self.stops}", flush=True)

    async def both_checked(self) -> None:
        def ready() -> bool:
            return all(view.left_out == () for view in self.watcher.views.values())

        if not await self.watcher.wait_for(ready, 1200):
            raise RuntimeError("the sync did not check both sources")
        # After a start, the first comparison of Slack has to end too, or it would not be a normal
        # state of the sync.
        while not self._ended("slack") or not self._ended("drive"):
            await asyncio.sleep(1)

    async def nothing_left(self) -> None:
        def nothing() -> bool:
            return not any(view.marks for view in self.watcher.views.values())

        if not await self.watcher.wait_for(nothing, 600):
            raise RuntimeError("search still finds texts of a test")

    def _ended(self, source: str) -> bool:
        lines = [line for line in self.process.lines("comparisons") if line["source"] == source]
        own = time.time() - (stopwatch() - self.process.started)
        return any("seconds" in line and line["started"] >= own for line in lines)


# The results


def describe_comparisons(process: SyncProcess) -> dict[str, Any]:
    """How long the comparisons take, how often they start and how many requests a minute."""
    result: dict[str, Any] = {}
    for source in SOURCES:
        lines = [line for line in process.lines("comparisons") if line["source"] == source]
        ended = [line["seconds"] for line in lines if "seconds" in line]
        starts = sorted({line["started"] for line in lines})
        gaps = [later - earlier for earlier, later in pairwise(starts)]
        result[source] = {
            "completed": len(ended),
            "seconds": [round(t, 1) for t in ended],
            "seconds_from_start_to_start": [round(t, 1) for t in gaps],
        }
    times = defaultdict(list)
    limited: Counter[str] = Counter()
    for line in process.lines("requests"):
        times[line["method"]].append(line["at"])
        limited[line["method"]] += line["status"] == 429
    result["requests_to_slack"] = {
        method: {
            "total": len(moments),
            "most_in_a_minute": most_in_a_minute(moments),
            "refused_by_the_rate_limit": limited[method],
        }
        for method, moments in sorted(times.items())
    }
    return result


def most_in_a_minute(moments: Iterable[float]) -> int:
    ordered = sorted(moments)
    first = most = 0
    for last, moment in enumerate(ordered):
        while moment - ordered[first] >= 60:
            first += 1
        most = max(most, last - first + 1)
    return most


def table(tries: Iterable[Try]) -> list[str]:
    """One line for each phase, source, kind and group of roles."""
    groups: dict[tuple[str, str, str, str], list[float]] = defaultdict(list)
    for entry in tries:
        for group in ("finds", "loses"):
            slowest = entry.slowest(group)
            if slowest is not None:
                groups[entry.phase, entry.source, entry.kind, group].append(slowest)
    lines = [
        "| Run | Source | Change | Role | Tries | Median | p95 | Slowest | 5 min missed |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for (phase, source, kind, group), times in groups.items():
        s = summarize(times)
        numbers = f"{s.tries} | {s.median:.1f} | {s.p95:.1f} | {s.slowest:.1f} | {s.failures}"
        lines.append(f"| {phase} | {source} | {kind} | {group} | {numbers} |")
    return lines


def report(run: Run, started: datetime, seed: int, problem: str) -> dict[str, Any]:
    watcher = run.watcher
    measured = [entry for entry in run.tries if entry.phase != "prepared"]
    return {
        "started": started.isoformat(timespec="seconds"),
        "minutes": round((stopwatch() - watcher.started) / 60, 1),
        "ended_early": problem,
        "amounts": asdict(run.amounts),
        "random_seed": seed,
        "goal_seconds": 300,
        "measured": len(measured),
        "missed_the_goal": sum(not entry.reached_goal for entry in measured),
        "found_without_access": [asdict(violation) for violation in watcher.violations],
        "searches": dict(watcher.searches),
        "sources_left_out_of_search": watcher.left_out,
        "longest_seconds_between_two_searches": round(watcher.longest_gap, 2),
        "gaps_of_more_than_a_second": watcher.long_gaps,
        "stop_of_the_sync_seconds": [round(t, 1) for t in run.process.stop_seconds],
        "after_15_minutes_without_a_sync": run.stops,
        "comparisons": describe_comparisons(run.process),
        "tries": [asdict(entry) for entry in run.tries],
    }


async def run_everything(amounts: Amounts, phases: Sequence[str], result: Path) -> int:
    settings = DriveSettings()
    migration: MigrationSettings = prepare_database(settings.live_db_name)
    tops = load_top_folders(settings.folders_file)
    slack_settings = SlackSettings()
    saved = load_channels(slack_settings.channels_file)
    question = OneQuestion(E5Embedder(), "Which file or message only measures the sync?")
    seed = secrets.randbelow(10**6)
    folder = Path(tempfile.mkdtemp(prefix="sync-timing-"))
    print(f"The log of the sync is in {folder}", flush=True)
    with http_client() as http, connect_as_admin(migration) as connection:
        files = Files(uploader(http, settings), {v: k for k, v in tops.labels.items()})
        slack = Slack(http, read_token(slack_settings, "seeder_bot_token"))
        by_label: dict[str, str] = {}
        for channel_id, channel in saved.channels.items():
            by_label.setdefault(channel.label, channel_id)
        messages = Messages(slack, by_label)
        files.read_names()
        async with create_pool(Settings(db_name=migration.db_name)) as pool:

            async def look(role: str) -> View:
                results = await search(pool, question, question.question, role=role, k=EVERYTHING)
                marks = {
                    found: result.container
                    for result in results
                    for found in MARK.findall(f"{result.title} {result.text}")
                }
                documents = sum(result.kind == "document" for result in results)
                return View(marks, documents, len(results) - documents, results.left_out)

            process = SyncProcess(folder)
            run = Run(
                Watcher(look, RULES.roles),
                files,
                messages,
                process,
                amounts,
                random.Random(seed),  # noqa: S311
                folder / "tries.jsonl",
            )
            started, problem = datetime.now(UTC), ""
            # Many changes of the burst are sent at the same time.
            loop = asyncio.get_running_loop()
            loop.set_default_executor(ThreadPoolExecutor(40))
            # Stops the sync and cleans up. A program in the background would ignore Ctrl+C.
            this = asyncio.current_task()
            assert this is not None  # noqa: S101
            for number in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(number, this.cancel)
            watching = asyncio.create_task(run.watcher.run())
            try:
                process.start()
                await run.both_checked()
                # An earlier run that crashed may have left something. It has to be gone first.
                await run.nothing_left()
                watching.cancel()
                run.watcher = Watcher(look, RULES.roles)
                watching = asyncio.create_task(run.watcher.run())
                await run.watcher.next_round()
                if "single" in phases:
                    await run.single_changes()
                if "burst" in phases:
                    await run.burst()
                if "stop" in phases:
                    await run.stop_and_start()
                if "lost" in phases:
                    await run.lost_events()
                if "silence" in phases:
                    await run.silence(connection)
            except BaseException as error:
                problem = type(error).__name__
                raise
            finally:
                cleaned = await asyncio.to_thread(clean, files, messages, saved.channels)
                print(f"Cleaned {cleaned}", flush=True)
                if not problem:
                    try:
                        await run.nothing_left()
                        print("No role finds any test text", flush=True)
                    except RuntimeError as error:
                        problem = str(error)
                await process.stop()
                watching.cancel()
                result.write_text(json.dumps(report(run, started, seed, problem), indent=1) + "\n")
                print(f"Saved {result}")
                print("\n".join(table(run.tries)))
                print(f"Found without access: {len(run.watcher.violations)}")
    return 0


def uploader(http: httpx2.Client, settings: DriveSettings) -> Drive:
    return Drive(http, UploaderTokens(http, settings.uploader_file, settings.uploader_token_file))


def clean(files: Files, messages: Messages, channels: Iterable[str]) -> dict[str, int]:
    return {"files": files.clean(), "messages": messages.clean(channels)}


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.sync_timing")
    names = ("single", "burst", "stop", "lost", "silence")
    parser.add_argument("--only", nargs="+", choices=names, default=names)
    parser.add_argument("--small", type=Path, help="try the program out, and save the result here")
    parser.add_argument("--clean", action="store_true", help="only remove what a crash has left")
    arguments = parser.parse_args()
    log_without_ids(logging.WARNING, "%(levelname)s %(message)s")
    for name in ("httpx2", "httpcore2", "alembic", "sentence_transformers"):
        logging.getLogger(name).setLevel(logging.WARNING)
    if arguments.clean:
        settings, slack = DriveSettings(), SlackSettings()
        with http_client() as http:
            files = Files(uploader(http, settings), {})
            messages = Messages(Slack(http, read_token(slack, "seeder_bot_token")), {})
            print(clean(files, messages, load_channels(slack.channels_file).channels))
        return 0
    amounts = SMALL if arguments.small else Amounts()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    result: Path = arguments.small or RESULTS / f"sync-timing-{stamp}.json"
    return asyncio.run(run_everything(amounts, arguments.only, result))


if __name__ == "__main__":
    sys.exit(main())
