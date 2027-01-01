"""Tests for the program that times the sync. Nothing here needs a network or a database.

The tests about times run on a virtual clock, so they do not depend on the speed of the computer.
"""

import asyncio
import json
import math
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx2
import pytest
import virtual_time
from fake_drive import FakeDrive, top
from fake_slack import FakeSlack

from copilot.drive.api import Drive
from copilot.drive.source import AUTHOR
from copilot.drive.sync import DriveSync
from copilot.slack.sync import SlackSync
from evaluation import timed_sync
from evaluation.sync_timing import (
    Files,
    Messages,
    OwnFile,
    OwnMessage,
    SyncProcess,
    describe_comparisons,
    mark,
    most_in_a_minute,
    readers,
    table,
)
from evaluation.sync_watch import MARK, Expected, Try, View, Watcher, measure, summarize

ALL = frozenset({"intern", "manager"})
MANAGER = frozenset({"manager"})
NOBODY: frozenset[str] = frozenset()

PERIOD = 0.005  # from one search to the next


@pytest.fixture(autouse=True)
def changes_take_no_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("evaluation.sync_watch.asyncio.to_thread", virtual_time.at_once)


def seen_after(seconds: float) -> object:
    """The next search notices a change, so never before it and at most one period later."""
    return pytest.approx(seconds + PERIOD / 2, abs=PERIOD / 2 + 1e-6)


class Search:
    """What each role finds, as a list of moments. Changes are planned after a change is made."""

    def __init__(self) -> None:
        self.marks: dict[str, dict[str, str]] = {"intern": {}, "manager": {}}

    async def look(self, role: str) -> View:
        await asyncio.sleep(0)
        return View(dict(self.marks[role]), 0, 0, ())


def try_out(
    expected: Expected,
    script: list[tuple[float, Callable[[Search], None]]],
    search: Search | None = None,
    change: Callable[[], None] = lambda: None,
) -> tuple[Try, Watcher]:
    """The script changes what search shows, some seconds after the change was confirmed."""
    search = search or Search()
    entry = Try("single", "drive", "new file", 0, None)

    async def run() -> Watcher:
        watcher = Watcher(search.look, ["intern", "manager"], virtual_time.now, PERIOD)
        watching = asyncio.create_task(watcher.run())
        measuring = asyncio.create_task(
            measure(watcher, entry, expected, change, virtual_time.now, give_up=0.5, hold=0.1)
        )
        passed = 0.0
        for after, action in script:
            await asyncio.sleep(after - passed)
            passed = after
            action(search)
        await measuring
        watching.cancel()
        return watcher

    return entry, virtual_time.run(run())


def show(role: str, *marks: str, place: str = "General") -> Callable[[Search], None]:
    return lambda search: search.marks[role].update(dict.fromkeys(marks, place))


def hide(role: str, *marks: str) -> Callable[[Search], None]:
    def action(search: Search) -> None:
        for one in marks:
            del search.marks[role][one]

    return action


def test_each_role_has_its_own_time() -> None:
    new = Expected(before=NOBODY, after=ALL, shows=frozenset({"a"}))

    entry, watcher = try_out(new, [(0.1, show("intern", "a")), (0.2, show("manager", "a"))])

    assert entry.seconds == {"intern": seen_after(0.1), "manager": seen_after(0.2)}
    assert entry.slowest("finds") == entry.seconds["manager"] and entry.slowest("loses") is None
    assert entry.reached_goal and watcher.violations == []


def test_change_that_never_arrives_is_a_failure() -> None:
    new = Expected(before=NOBODY, after=ALL, shows=frozenset({"a"}))

    entry, _ = try_out(new, [(0.1, show("intern", "a"))])

    assert entry.seconds["manager"] is None and not entry.reached_goal
    assert entry.slowest("finds") == math.inf


def test_change_that_arrives_wrongly_is_a_failure() -> None:
    """The new text is there, and the old one still is too."""
    search = Search()
    show("manager", "old")(search)
    edit = Expected(
        before=MANAGER, after=MANAGER, shows=frozenset({"new"}), hides=frozenset({"old"})
    )

    entry, watcher = try_out(edit, [(0.05, show("manager", "new"))], search)

    assert entry.seconds == {"intern": seen_after(0), "manager": None}
    assert entry.groups == {"intern": "never", "manager": "finds"}
    assert not entry.reached_goal and watcher.violations == []


def test_move_counts_when_the_new_place_is_shown() -> None:
    search = Search()
    for role in ALL:
        show(role, "a")(search)
    move = Expected(before=ALL, after=MANAGER, shows=frozenset({"a"}), place="Finance")

    entry, watcher = try_out(
        move, [(0.1, hide("intern", "a")), (0.2, show("manager", "a", place="Finance"))], search
    )

    assert entry.groups == {"intern": "loses", "manager": "finds"}
    assert entry.slowest("loses") == seen_after(0.1)
    assert entry.slowest("finds") == seen_after(0.2)
    assert watcher.violations == []


def test_result_that_does_not_stay_is_timed_until_it_does() -> None:
    search = Search()
    show("manager", "a")(search)
    gone = Expected(before=MANAGER, after=NOBODY, hides=frozenset({"a"}))

    entry, _ = try_out(
        gone,
        [(0.03, hide("manager", "a")), (0.08, show("manager", "a")), (0.2, hide("manager", "a"))],
        search,
    )

    assert entry.returns == 1
    assert entry.seconds["manager"] == seen_after(0.2)


def test_role_without_access_is_noticed_at_any_moment() -> None:
    new = Expected(before=NOBODY, after=MANAGER, shows=frozenset({"a"}))

    _, watcher = try_out(
        new,
        [(0.05, show("intern", "a")), (0.07, hide("intern", "a")), (0.1, show("manager", "a"))],
    )

    assert [(v.role, v.source) for v in watcher.violations] == [("intern", "drive")]


def test_text_that_comes_back_after_it_was_gone_is_noticed() -> None:
    search = Search()
    show("manager", "a")(search)

    async def run() -> Watcher:
        watcher = Watcher(search.look, ["intern", "manager"], virtual_time.now, PERIOD)
        watching = asyncio.create_task(watcher.run())
        gone = Expected(before=MANAGER, after=NOBODY, hides=frozenset({"a"}))
        entry = Try("single", "drive", "trash", 0, None)
        await measure(
            watcher,
            entry,
            gone,
            lambda: hide("manager", "a")(search),
            virtual_time.now,
            hold=0.02,
        )
        assert entry.reached_goal and not watcher.violations
        show("manager", "a")(search)
        await watcher.next_round()
        await watcher.next_round()
        watching.cancel()
        return watcher

    assert [v.role for v in virtual_time.run(run()).violations] == ["manager"]


def test_change_that_the_source_refuses_is_kept_as_a_failure() -> None:
    def refuse() -> None:
        raise ValueError("a name that must not be saved")

    new = Expected(before=NOBODY, after=ALL, shows=frozenset({"a"}))

    entry, _ = try_out(new, [], change=refuse)

    assert entry.problem == "ValueError" and not entry.reached_goal


@pytest.mark.parametrize(
    ("times", "median", "p95", "failures"),
    [
        ([3.0, 1.0, 2.0], 2, 3, 0),
        ([float(n) for n in range(1, 21)], 10.5, 19, 0),
        ([1.0, 2.0, 299.9, 300.0], 150.95, 300, 1),
        ([1.0, math.inf], math.inf, math.inf, 1),
    ],
)
def test_summary(times: list[float], median: float, p95: float, failures: int) -> None:
    summary = summarize(times)

    assert (summary.tries, summary.failures) == (len(times), failures)
    assert summary.median == pytest.approx(median) and summary.p95 == p95
    assert summary.slowest == max(times)


def test_table_shows_a_change_that_never_arrived() -> None:
    entry = Try("single", "slack", "deletion", 0, None, groups={"intern": "loses"})
    entry.seconds = {"intern": None}

    assert table([entry])[-1] == "| single | slack | deletion | loses | 1 | inf | inf | inf | 1 |"


def test_requests_are_counted_in_any_60_seconds() -> None:
    assert most_in_a_minute([]) == 0
    assert most_in_a_minute([0, 30, 59.9, 60, 61, 200]) == 4


def test_marks_are_unique_and_found_in_a_text() -> None:
    marks = {mark() for _ in range(100)}

    assert len(marks) == 100
    assert set(MARK.findall(" ".join(f"Its word is {m}." for m in marks))) == marks


def test_readers_follow_the_rules() -> None:
    assert readers("general") == {"intern", "support", "manager", "admin"}
    assert readers("finance") == {"manager"} and readers("executive") == NOBODY


def test_only_test_files_go_to_the_trash() -> None:
    google = FakeDrive()
    google.add("seeded", top("general"), "A real document", "Real")
    files = Files(google.drive(), {"general": top("general")})
    file = OwnFile("", top("general"), "zq1", "zq2")
    files.create(file)
    files.edit(file, "zq3")
    files.rename(file, "zq4")

    stored = google.drive().get(file.id)
    assert stored is not None and stored.name == "Timing test zq4"
    assert stored.properties[AUTHOR] == "Timing Test"
    assert files.clean() == 1

    left = google.drive().list_files("trashed = false")
    assert "seeded" in {item.id for item in left} and file.id not in {item.id for item in left}
    assert files.clean() == 0


def test_only_test_messages_are_deleted() -> None:
    fake = FakeSlack()
    fake.add_channel("C1", "general")
    fake.channels["C1"].members.add("USEEDER")
    kept = fake.say("C1", "A real message")
    deleted: list[str] = []
    messages = Messages(fake.slack("seeder-token"), {"general": "C1"})
    first = OwnMessage("C1", "zq1")
    messages.post(first)
    messages.post(OwnMessage("C1", "zq2", thread=first.ts))
    messages.delete = lambda message: deleted.append(message.ts)  # type: ignore[method-assign]

    assert messages.clean(["C1"]) == 2

    assert kept not in deleted and deleted[-1] == first.ts


@pytest.fixture
def restored() -> Iterator[None]:
    """The timed sync replaces methods for its whole process, and here for one test only."""
    saved = (Drive.changes, DriveSync.check, SlackSync.compare, SlackSync.note)
    yield
    Drive.changes, DriveSync.check, SlackSync.compare, SlackSync.note = saved  # type: ignore[method-assign]


@pytest.mark.usefixtures("restored")
def test_blind_sync_hears_nothing_of_a_change() -> None:
    google = FakeDrive()
    drive = google.drive()
    position = drive.start_position()
    google.add("new", top("general"), "Text", "New")
    assert drive.changes(position)[0]

    timed_sync.lose_events()

    changes, later = drive.changes(position)
    assert changes == [] and later != position


def test_notes_have_only_times_and_methods(tmp_path: Path) -> None:
    fake = FakeSlack()
    fake.add_channel("CSECRET", "secret-name")
    fake.fail("conversations.info", httpx2.Response(429, headers={"Retry-After": "0"}))
    notebook = timed_sync.Notebook(tmp_path)

    http = timed_sync.count_requests(notebook, fake.client)()
    for _ in range(2):
        http.get(
            "https://slack.com/api/conversations.info",
            params={"channel": "CSECRET"},
            headers={"Authorization": "Bearer reader-token"},
        )

    text = (tmp_path / "requests.jsonl").read_text()
    lines = [json.loads(line) for line in text.splitlines()]
    assert [(line["method"], line["status"]) for line in lines] == [
        ("conversations.info", 429),
        ("conversations.info", 200),
    ]
    assert "CSECRET" not in text and "token" not in text


def test_description_of_the_comparisons(tmp_path: Path) -> None:
    notebook = timed_sync.Notebook(tmp_path)
    for start in (1000.0, 1240.0, 1480.0):
        notebook.write("comparisons", source="slack", started=start)
        if start < 1480:
            notebook.write("comparisons", source="slack", started=start, seconds=180.04)
    notebook.write("requests", at=1.0, method="conversations.replies", status=429)

    result = describe_comparisons(SyncProcess(tmp_path))

    assert result["slack"] == {
        "completed": 2,
        "seconds": [180.0, 180.0],
        "seconds_from_start_to_start": [240.0, 240.0],
    }
    assert result["requests_to_slack"]["conversations.replies"]["refused_by_the_rate_limit"] == 1
