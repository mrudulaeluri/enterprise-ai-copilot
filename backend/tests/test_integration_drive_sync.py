"""Integration tests for the sync of Google Drive. Start the local stack with "make up" first.

Drive is a fake that lives in memory, so there is no network and no credential. The database is
a real one, which is created for these tests and dropped at the end.
"""

import asyncio
import logging
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx2
import pytest
from fake_drive import FOLDERS, ROOT, FakeDrive, error, top
from fakes import FakeEmbedder, FakeSource, document, message
from psycopg import Connection, sql

from copilot.config import APP_ROLE, MigrationSettings
from copilot.database import connect_as_admin, create_pool
from copilot.drive import sync as sync_module
from copilot.drive.api import SHORTCUT, DriveError
from copilot.drive.source import SOURCE, DriveSource
from copilot.drive.sync import DriveSync, run
from copilot.ingest import IngestError, ingest
from copilot.live import WITHHELD, AccessLostError, AlreadyRunningError, prepare_database
from copilot.permissions import load_permissions
from copilot.search import search

pytestmark = pytest.mark.integration

RULES = load_permissions()
CODE = "## Code\n\nThe gate code is 4711.\n"
RATE_LIMIT = error(403, "userRateLimitExceeded")


@pytest.fixture(scope="module")
def live_settings() -> Iterator[MigrationSettings]:
    name = f"drive_test_{secrets.token_hex(4)}"
    try:
        yield prepare_database(name)
    finally:
        with connect_as_admin(MigrationSettings()) as connection:
            connection.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
            )


@dataclass
class Live:
    """A fake Drive, a real index and a sync between them."""

    google: FakeDrive
    settings: MigrationSettings
    connection: Connection
    embedder: FakeEmbedder
    sync: DriveSync

    def restart(self) -> None:
        """What a new process does. Nothing in memory survives."""
        self.sync = DriveSync(self.connection, self.google.drive(), FOLDERS, self.embedder)

    def round(self, compare: bool = False) -> None:
        self.sync.check(compare=compare)
        self.sync.fetch()

    def labels(self) -> dict[str, str]:
        rows = self.connection.execute("SELECT external_id, label FROM kb.documents")
        return dict(rows.fetchall())

    def find(self, role: str, question: str = "gate code 4711") -> set[str]:
        """What a real search returns to the role, with both locks."""

        async def work() -> set[str]:
            async with create_pool(self.settings) as pool:
                results = await search(pool, FakeEmbedder(), question, role=role, k=50)
                return {result.document_id for result in results}

        return asyncio.run(work())

    def actions(self, file_id: str) -> list[str]:
        rows = self.connection.execute(
            "SELECT action FROM sync.events WHERE external_id = %s ORDER BY id", (file_id,)
        )
        return [action for (action,) in rows]

    def saved_position(self) -> str | None:
        row = self.connection.execute("SELECT position FROM sync.positions").fetchone()
        return row[0] if row else None

    def everything(self) -> list[Any]:
        """Every row with the transaction that wrote it, so a repeated write shows up."""
        tables = ["kb.documents", "kb.chunks", "sync.positions", "sync.files", "sync.events"]
        return [
            self.connection.execute(f"SELECT xmin::text, t::text FROM {t} t ORDER BY 2").fetchall()  # noqa: S608
            for t in tables
        ]


@pytest.fixture
def live(live_settings: MigrationSettings) -> Iterator[Live]:
    google = FakeDrive()
    with connect_as_admin(live_settings) as connection:
        connection.execute("TRUNCATE kb.documents, sync.positions, sync.events CASCADE")
        connection.execute("UPDATE kb.source_checks SET checked_at = NULL")
        embedder = FakeEmbedder()
        sync = DriveSync(connection, google.drive(), FOLDERS, embedder)
        yield Live(google, live_settings, connection, embedder, sync)


@pytest.fixture
def started(live: Live) -> Live:
    """One file that is open to everybody, one for managers, and a sync that is up to date."""
    live.google.add("open", top("general"), CODE, "Open gate")
    live.google.add("closed", top("finance"), CODE, "Closed gate")
    live.round()
    assert live.labels() == {"open": "general", "closed": "finance"}
    return live


# The cases that must work


def test_first_sync_stores_every_document_with_the_label_of_its_folder(live: Live) -> None:
    for label in RULES.labels:
        folder = live.google.add_folder(f"sub-{label}", "Guides", top(label))
        live.google.add(f"d-{label}", folder, CODE, f"Gate {label}")

    live.round()

    assert live.labels() == {f"d-{label}": label for label in RULES.labels}
    for role in RULES.roles:
        assert live.find(role) == {f"d-{label}" for label in RULES.readable_labels(role)}
    rows = live.connection.execute("SELECT DISTINCT source, container FROM kb.documents").fetchall()
    assert (SOURCE, "Finance/Guides") in rows and len(rows) == len(RULES.labels)


def test_new_file(started: Live) -> None:
    started.google.add("new", top("general"), "A blue gate.", "Blue")

    started.round()

    assert "new" in started.find("intern")
    assert started.actions("new") == ["added"]


def test_edited_text(started: Live) -> None:
    started.google.edit("open", "## Code\n\nThe gate code is 9999.\n")

    started.round()

    texts = started.connection.execute(
        "SELECT text FROM kb.chunks WHERE document_id = 'open'"
    ).fetchall()
    assert texts == [("The gate code is 9999.",)]
    assert started.actions("open") == ["added", "edited"]


def test_new_title(started: Live) -> None:
    started.google.rename("open", "North entrance")

    started.round()

    titles = started.connection.execute("SELECT title FROM kb.documents WHERE label = 'general'")
    assert titles.fetchall() == [("North entrance",)]
    # The title is part of what is embedded.
    assert started.embedder.embedded[-1].startswith("North entrance\n")


def test_moved_file_is_lost_for_one_role_and_found_by_the_other(started: Live) -> None:
    """At the very next search, and before any text is fetched."""
    assert started.find("intern") == {"open"}
    assert started.find("admin") == {"open"}
    embedded = len(started.embedder.embedded)
    started.google.move("open", top("security"))

    started.sync.check()

    assert started.find("intern") == set()
    assert started.find("manager") == {"closed"}
    assert started.find("admin") == {"open"}
    started.sync.fetch()
    assert started.find("intern") == set()
    assert started.find("admin") == {"open"}
    assert len(started.embedder.embedded) == embedded  # Only the label is new.
    assert started.actions("open")[:2] == ["added", "relabeled"]


@pytest.mark.parametrize("reports_contents", [True, False])
def test_moved_folder_with_files(started: Live, reports_contents: bool) -> None:
    """Whether or not Drive reports the files in it."""
    folder = started.google.add_folder("folder", "Plans", top("general"))
    below = started.google.add_folder("below", "Old plans", folder)
    started.google.add("f1", folder, CODE, "One")
    started.google.add("f2", below, CODE, "Two")
    started.round()
    assert started.find("intern") == {"open", "f1", "f2"}
    started.google.reports_contents = reports_contents
    started.google.move("folder", top("finance"))

    started.sync.check()

    assert started.find("intern") == {"open"}
    assert started.find("manager") == {"open", "closed", "f1", "f2"}
    started.sync.fetch()
    paths = started.connection.execute("SELECT container FROM kb.documents WHERE title = 'Two'")
    assert paths.fetchall() == [("Finance/Plans/Old plans",)]


@pytest.mark.parametrize("target", [None, "elsewhere", ROOT])
def test_file_moved_out_of_the_top_folders(started: Live, target: str | None) -> None:
    started.google.add_folder("elsewhere", "General", None)  # The name means nothing.
    started.google.move("open", target)

    started.sync.check()

    assert started.labels() == {"closed": "finance"}
    assert started.actions("open") == ["added", "removed"]


def test_file_in_the_trash_and_restored(started: Live) -> None:
    started.google.trash("open")
    started.sync.check()
    assert started.find("intern") == set()

    started.google.trash("open", False)
    started.round()

    assert started.find("intern") == {"open"}
    assert started.actions("open") == ["added", "removed", "added"]


@pytest.mark.parametrize("reports_contents", [True, False])
@pytest.mark.parametrize("how", ["trash", "delete"])
def test_deleted_folder(started: Live, how: str, reports_contents: bool) -> None:
    folder = started.google.add_folder("folder", "Plans", top("general"))
    started.google.add("f1", folder, CODE, "One")
    started.round()
    started.google.reports_contents = reports_contents
    getattr(started.google, how)("folder")

    started.sync.check()

    assert started.labels() == {"open": "general", "closed": "finance"}
    if how == "trash":
        started.google.trash("folder", False)
        started.round()
        assert started.find("intern") == {"open", "f1"}


def test_files_of_a_folder_in_the_trash_disappear_before_google_marks_them(started: Live) -> None:
    """The mark reaches the files late, so the folder itself has to be looked at."""
    folder = started.google.add_folder("folder", "Plans", top("general"))
    started.google.add("f1", folder, CODE, "One")
    started.round()
    started.google.trash_is_late = True

    started.google.trash("folder")
    started.round()
    assert "f1" not in started.labels()
    started.google.pass_the_trash_on()

    # Restored, but the file still says that it is in the trash.
    started.google.trash("folder", False)
    started.round()
    assert "f1" not in started.labels()
    started.google.pass_the_trash_on()
    started.round()
    assert started.labels()["f1"] == "general"


def test_new_version_without_a_change_is_only_noted(started: Live) -> None:
    before = started.everything()
    embedded = len(started.embedder.embedded)
    started.google.touch("open")

    started.round()

    documents, chunks, _, _, events = started.everything()
    assert [documents, chunks, events] == [before[0], before[1], before[4]]
    assert len(started.embedder.embedded) == embedded


def test_reader_loses_access(started: Live) -> None:
    """Everything becomes unsearchable at once, and the sync stops."""
    started.google.share(ROOT, False)

    with pytest.raises(AccessLostError, match="2 documents of Drive were made unsearchable"):
        started.sync.check()

    assert set(started.labels().values()) == {WITHHELD}
    assert all(started.find(role) == set() for role in RULES.roles)

    # A restart without access changes nothing, and with access it only gives the labels back.
    started.restart()
    with pytest.raises(AccessLostError):
        started.sync.check()
    embedded = len(started.embedder.embedded)
    started.google.share(ROOT, True)
    started.restart()
    started.round(compare=True)
    assert started.labels() == {"open": "general", "closed": "finance"}
    assert len(started.embedder.embedded) == embedded


def test_reader_loses_access_to_one_file(started: Live) -> None:
    started.google.share("open", False)

    started.sync.check()

    assert started.labels() == {"closed": "finance"}


# Safety


def test_withheld_is_a_label_that_nobody_can_read() -> None:
    assert WITHHELD not in RULES.labels


def test_labels_and_removals_do_not_wait_for_texts(started: Live) -> None:
    started.google.add("gone", top("general"), CODE, "Gone")
    started.round()
    started.google.fail("/export", error(500), times=1000)
    started.google.add("first", top("general"), CODE, "First")
    started.google.move("open", top("finance"))
    started.google.trash("gone")

    started.sync.check()
    assert started.google.count("/export") == 3  # From before.
    started.sync.fetch()

    assert started.labels() == {"open": "finance", "closed": "finance"}
    assert started.find("intern") == set()
    assert started.find("manager") == {"open", "closed"}


def test_new_label_never_opens_an_old_text(started: Live) -> None:
    """A secret is taken out of a file, and then the file is moved to a more open folder."""
    started.google.edit("closed", "## Code\n\nAsk the gate for the code.\n")
    started.google.move("closed", top("general"))
    started.google.fail("/export", error(500), times=2)

    started.round()

    assert started.labels()["closed"] == WITHHELD
    assert started.find("intern") == {"open"}
    assert started.find("manager") == {"open"}
    started.round()
    assert started.find("intern") == {"open", "closed"}
    texts = started.connection.execute("SELECT text FROM kb.chunks WHERE document_id = 'closed'")
    assert texts.fetchall() == [("Ask the gate for the code.",)]


def test_file_that_moves_while_its_text_is_fetched(live: Live) -> None:
    """The label is read again after the text, so the file never appears with the old one."""
    live.google.add("d1", top("general"), CODE)

    def move_now(request: httpx2.Request) -> None:
        if "/export" in str(request.url) and live.google.items["d1"].parent == top("general"):
            live.google.move("d1", top("finance"))

    live.google.faults.append(move_now)
    live.round()

    assert live.labels() == {"d1": "finance"}
    assert live.actions("d1") == ["added"]


@pytest.mark.parametrize("inner", ["finance", "executive"])
def test_top_folder_inside_another_one_has_no_clear_label(started: Live, inner: str) -> None:
    started.google.add("d1", top(inner), CODE)
    started.google.move(top(inner), top("general"))

    started.round()

    assert "d1" not in started.labels()
    assert started.find("intern") == {"open"}


def test_renamed_top_folder_changes_no_label(started: Live) -> None:
    started.google.rename(top("general"), "Finance")
    started.google.rename(top("finance"), "General")

    started.round()

    assert started.labels() == {"open": "general", "closed": "finance"}


def test_other_file_types_are_skipped_and_reported(
    started: Live, caplog: pytest.LogCaptureFixture
) -> None:
    started.google.add("cut", top("general"), "")
    started.google.items["cut"].mime_type = SHORTCUT
    started.google.add("pdf", top("general"), "")
    started.google.items["pdf"].mime_type = "application/pdf"

    started.round()
    started.round(compare=True)

    assert set(started.labels()) == {"open", "closed"}
    lines = [record.getMessage() for record in caplog.records if "NOT SEARCH" in record.message]
    assert lines == [
        f"NOT SEARCHABLE: file cut is a {SHORTCUT}",
        "NOT SEARCHABLE: file pdf is a application/pdf",
    ]


def test_file_without_a_readable_text_loses_its_old_one(started: Live) -> None:
    started.google.edit("open", "Very long.")
    started.google.fail("/files/open/export", error(403, "exportSizeLimitExceeded"), times=1)

    started.round()

    assert started.labels() == {"closed": "finance"}
    assert started.saved_position() is not None


# Errors are not deleted files


@pytest.mark.parametrize(
    "answer",
    [
        error(500),
        error(429),
        RATE_LIMIT,
        error(403, "insufficientFilePermissions"),
        httpx2.Response(200, json={}),
        httpx2.Response(200, json={"files": [], "incompleteSearch": True}),
        httpx2.Response(200, content=b"<html>Sorry</html>"),
        httpx2.ReadTimeout("slow"),
    ],
)
@pytest.mark.parametrize("skip", [0, 1])
def test_failed_list_removes_nothing(
    started: Live, answer: httpx2.Response | Exception, skip: int
) -> None:
    """Also if the first page was fine and the second one breaks off."""
    started.google.page_size = 5
    before = started.everything()
    started.google.fail("/files?", answer, times=1000, skip=skip)

    with pytest.raises(DriveError):
        started.sync.check(compare=True)

    assert started.everything() == before


@pytest.mark.parametrize("skip", [0, 1])
def test_failed_changes_are_read_again(started: Live, skip: int) -> None:
    started.google.page_size = 1
    started.google.move("open", top("finance"))
    started.google.trash("closed")
    before = started.everything()
    started.google.fail("/changes?", error(500), times=7, skip=skip)

    with pytest.raises(DriveError):
        started.sync.check()

    assert started.everything() == before
    started.round()
    assert started.labels() == {"open": "finance"}


def test_file_that_cannot_be_checked_stays_and_does_not_stop_the_others(started: Live) -> None:
    started.google.move("closed", top("general"))
    started.google.move("open", top("finance"))
    started.google.fail("/files/closed", error(500), times=7)
    position = started.saved_position()

    with pytest.raises(DriveError):
        started.sync.check()

    assert started.labels() == {"open": "finance", "closed": "finance"}
    assert started.saved_position() == position
    started.round()
    assert started.labels() == {"open": "finance", "closed": "general"}


def test_outdated_list_removes_nothing(started: Live) -> None:
    """The list misses a file, but Drive still has it when it is asked for the file."""
    started.google.fail(
        "/files?",
        httpx2.Response(200, json={"files": [started.google._json(started.google.items["open"])]}),
    )
    before = started.everything()

    started.round(compare=True)

    assert started.everything() == before


def test_empty_list_stops_the_sync(started: Live) -> None:
    started.google.fail("/files?", httpx2.Response(200, json={"files": []}))

    with pytest.raises(AccessLostError, match="empty"):
        started.sync.check(compare=True)

    assert all(started.find(role) == set() for role in RULES.roles)
    assert started.actions("open") == ["added", "withheld"]


def test_loop_goes_on_after_an_error_but_not_without_access(started: Live) -> None:
    pauses: list[float] = []
    started.google.fail("/changes?", error(500), times=7)
    started.google.add("new", top("general"), CODE)

    run(started.sync, rounds=2, sleep=pauses.append)

    assert "new" in started.labels()
    assert all(0 < pause <= sync_module.POLL_SECONDS for pause in pauses)
    started.google.share(ROOT, False)
    with pytest.raises(AccessLostError):
        run(started.sync, rounds=2, sleep=pauses.append)


def test_loop_compares_everything_every_4_minutes(started: Live) -> None:
    now = [1000.0]

    def sleep(seconds: float) -> None:
        now[0] += max(seconds, 1)

    lists = started.google.count("GET https://www.googleapis.com/drive/v3/files?")
    # The fetch step uses the real clock, and nothing is waiting here.
    run(started.sync, rounds=17, clock=lambda: now[0], sleep=sleep)

    after = started.google.count("GET https://www.googleapis.com/drive/v3/files?")
    assert after - lists == 3  # At 0, 4 and 8 minutes.


# Limits and tokens of Google


def test_long_lists_come_in_pages(live: Live) -> None:
    live.google.page_size = 3
    names = {live.google.add(f"d{n}", top("general"), CODE, f"Gate {n}") for n in range(10)}
    live.round()
    assert set(live.labels()) == names

    for name in names:
        live.google.move(name, top("finance"))
    live.sync.check()

    assert set(live.labels().values()) == {"finance"}


def test_rate_limit_is_waited_out(live: Live) -> None:
    live.google.add("d1", top("general"), CODE)
    live.google.fail("/files?", RATE_LIMIT, times=3)
    live.google.fail("/files?", error(429, "rateLimitExceeded", **{"Retry-After": "30"}))

    live.round()

    assert live.labels() == {"d1": "general"}
    first, second, third, asked = live.google.waits
    assert 1 <= first < 2 <= second < 3 < 4 <= third < 5
    assert asked == 30


def test_expired_access_token_is_replaced(started: Live) -> None:
    started.google.accepted_token = "token-1"  # noqa: S105
    started.google.move("open", top("finance"))

    started.round()

    assert started.labels()["open"] == "finance"


def test_unknown_position_leads_to_a_complete_comparison(started: Live) -> None:
    started.google.move("open", top("finance"))
    started.connection.execute("UPDATE sync.positions SET position = '1'")
    started.restart()

    started.round()

    assert started.labels() == {"open": "finance", "closed": "finance"}
    assert int(started.saved_position() or 0) > 100


# Crashes and restarts


class CrashError(BaseException):
    """Like a killed process: no handler of the sync catches it."""


@pytest.mark.parametrize("step", ["_store", "_save_position", "_fetch", "_relabel", "_record"])
def test_crash_between_two_steps_loses_and_repeats_nothing(
    started: Live, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    started.google.add("new", top("general"), CODE, "New")
    started.google.move("open", top("finance"))
    started.google.edit("closed", "The gate code is new.")
    position = started.saved_position()

    def crash(*_: object, **__: object) -> None:
        raise CrashError

    with monkeypatch.context() as patch:
        patch.setattr(DriveSync, step, crash)
        with pytest.raises(CrashError):
            started.round()
    assert started.saved_position() == position

    started.restart()
    started.round()

    assert started.labels() == {"open": "finance", "closed": "finance", "new": "general"}
    assert started.actions("new") == ["added"]
    assert started.actions("closed") == ["added", "edited"]
    assert started.actions("open").count("relabeled") == 1
    assert started.saved_position() != position


def test_crash_in_the_middle_of_a_document_stores_none_of_it(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    live.google.add("d1", top("general"), CODE + "\n## Docks\n\nThe docks.\n")
    with monkeypatch.context() as patch:
        patch.setattr(DriveSync, "_record", lambda *_: (_ for _ in ()).throw(CrashError()))
        with pytest.raises(CrashError):
            live.round()

    assert live.everything() == [[], [], [], [], []]


def test_changes_during_a_break_are_found_at_the_next_start(started: Live) -> None:
    started.google.trash("closed")
    started.google.add("new", top("people"), CODE)
    started.restart()

    started.round()

    assert started.labels() == {"open": "general", "new": "people"}


def test_file_that_arrives_during_the_first_list_is_not_lost(live: Live) -> None:
    live.google.add("d1", top("general"), CODE)

    def add_after_the_list(request: httpx2.Request) -> httpx2.Response | None:
        if "/files?" not in str(request.url) or "late" in live.google.items:
            return None
        answer = live.google._list(dict(request.url.params))
        live.google.add("late", top("general"), CODE)
        return answer

    live.google.faults.append(add_after_the_list)
    live.round()
    live.round()

    assert set(live.labels()) == {"d1", "late"}


def test_position_is_not_saved_while_a_text_is_missing(started: Live) -> None:
    position = started.saved_position()
    started.google.add("new", top("general"), CODE)
    started.google.fail("/export", error(503), times=2)

    started.round()

    assert started.sync.waiting == 1
    assert started.saved_position() == position
    started.round()
    assert "new" in started.labels()
    assert started.saved_position() != position


def test_second_sync_without_changes_writes_nothing(started: Live) -> None:
    before = started.everything()
    embedded = len(started.embedder.embedded)
    exports = started.google.count("/export")

    started.round()
    started.round(compare=True)
    started.restart()
    started.round(compare=True)

    assert started.everything() == before
    assert len(started.embedder.embedded) == embedded
    assert started.google.count("/export") == exports


def test_new_rules_for_texts_read_them_again(
    started: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing has changed in Drive, but the program would write the rows in another way."""
    exports = started.google.count("/export")
    monkeypatch.setattr(sync_module, "MARKDOWN_VERSION", 99)
    started.restart()

    started.round(compare=True)
    assert started.google.count("/export") == exports + 2
    assert started.actions("open") == ["added"]  # The text came out the same.

    before = started.everything()
    started.round(compare=True)
    assert started.everything() == before


def test_two_syncs_never_run_at_the_same_time(started: Live) -> None:
    with connect_as_admin(started.settings) as other:
        with pytest.raises(AlreadyRunningError):
            DriveSync(other, started.google.drive(), FOLDERS, FakeEmbedder())
        started.connection.execute("SELECT pg_advisory_unlock_all()")
        DriveSync(other, started.google.drive(), FOLDERS, FakeEmbedder())


# Records and other sources


def test_every_change_has_its_times(started: Live) -> None:
    started.google.move("open", top("finance"))
    happened = started.google.now
    started.round()

    rows = started.connection.execute(
        "SELECT action, old_label, new_label, happened_at, noticed_at, done_at FROM sync.events"
        " WHERE external_id = 'open' ORDER BY id"
    ).fetchall()

    action, old, new, when, noticed, done = rows[1]
    assert (action, old, new, when) == ("relabeled", "general", "finance", happened)
    assert isinstance(noticed, datetime) and noticed < done


def test_time_of_a_comparison_is_saved_when_every_text_is_stored(live: Live) -> None:
    def compared() -> list[Any]:
        return live.connection.execute(
            "SELECT source, compared_at FROM sync.comparisons"
        ).fetchall()

    live.connection.execute("DELETE FROM sync.comparisons")
    live.google.add("open", top("general"), CODE, "Open gate")
    live.google.fail("/export", error(500), times=2)

    live.round(compare=True)
    assert compared() == []
    live.round()
    [(source, first)] = compared()
    assert source == SOURCE
    live.round()  # Only asks for changes, which is no comparison.
    assert compared() == [(SOURCE, first)]
    live.round(compare=True)
    assert compared()[0][1] > first


def checked(live: Live) -> datetime | None:
    row = live.connection.execute(
        "SELECT checked_at FROM kb.source_checks WHERE source = 'drive'"
    ).fetchone()
    assert row is not None
    moment: datetime | None = row[0]
    return moment


def test_only_a_complete_check_without_errors_counts(started: Live) -> None:
    first = checked(started)
    assert first is not None

    started.round()  # Only the changes. Drive could have missed one.
    assert checked(started) == first
    started.google.fail("/files?", error(500), times=9)
    with pytest.raises(DriveError):
        started.round(compare=True)
    started.google.faults.clear()
    assert checked(started) == first
    started.google.move("open", top("finance"))
    started.google.fail("/files/open", error(400), times=1)
    with pytest.raises(DriveError):  # The list was complete, but one label is not settled.
        started.round(compare=True)
    assert checked(started) == first

    started.round(compare=True)
    second = checked(started)
    assert second is not None and second > first


def test_check_counts_from_its_start_and_does_not_wait_for_texts(started: Live) -> None:
    before = started.connection.execute("SELECT clock_timestamp()").fetchone()
    started.google.add("new", top("general"), CODE, "New")
    started.google.fail("/export", error(500), times=2)
    listed: list[Any] = []
    original = started.sync._drive.list_files

    def list_files(query: str = "") -> Any:
        listed.append(started.connection.execute("SELECT clock_timestamp()").fetchone())
        return original(query)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(started.sync._drive, "list_files", list_files)
        started.round(compare=True)

    moment = checked(started)
    assert before is not None and moment is not None
    assert before[0] < moment < listed[0][0]
    assert "new" not in started.labels()


def test_reader_without_access_does_not_count_as_checked(started: Live) -> None:
    first = checked(started)
    started.google.share(ROOT, False)

    with pytest.raises(AccessLostError):
        started.round(compare=True)

    assert checked(started) == first


def test_stopped_sync_hides_the_source_and_a_new_start_brings_it_back(started: Live) -> None:
    assert started.find("manager") == {"open", "closed"}
    started.google.trash("closed")
    started.connection.execute(
        "UPDATE kb.source_checks SET checked_at = checked_at - interval '16 minutes'"
    )
    assert started.find("manager") == started.find("intern") == set()

    started.restart()
    assert started.find("manager") == set()
    started.round(compare=True)

    assert started.find("manager") == started.find("intern") == {"open"}


def test_logs_contain_no_title_and_no_text(live: Live, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    long = "Marrowbone " * 60
    live.google.add("d1", top("executive"), f"## Marrowbone\n\n{long}\n", "Marrowbone plan")
    live.google.add("d2", ROOT, "Marrowbone", "Marrowbone")
    live.google.fail("/files?", error(500))
    live.round()
    live.google.edit("d1", "Marrowbone.")
    live.google.fail("/export", error(500), times=2)
    live.round()
    live.round()

    assert "File d1: added" in caplog.text and "too long" in caplog.text
    assert "next try" in caplog.text
    for secret in ("Marrowbone", "secret-message", "token-0"):
        assert secret not in caplog.text


def test_sources_do_not_touch_each_other(started: Live) -> None:
    chat = [message(0, "The gate code", label="general")]
    ingest(started.connection, FakeSource([], chat), FakeEmbedder(), "slack")
    slack = "C1:2026-03-02"
    assert set(started.labels()) == {"open", "closed", slack}

    started.google.trash("open")
    started.round(compare=True)
    assert set(started.labels()) == {"closed", slack}

    other = [message(3000, "Another day", label="general")]
    ingest(started.connection, FakeSource([], other), FakeEmbedder(), "slack")
    assert set(started.labels()) == {"closed", "C1:2026-03-04"}

    started.google.share(ROOT, False)
    with pytest.raises(AccessLostError):
        started.round()
    assert started.labels() == {"closed": WITHHELD, "C1:2026-03-04": "general"}


def test_source_cannot_take_over_a_row_of_another(started: Live) -> None:
    before = started.everything()

    with pytest.raises(IngestError, match="another source"):
        ingest(started.connection, FakeSource([document("open", "Mine.")]), FakeEmbedder())

    assert started.everything() == before


def test_connector_fills_an_index_like_any_other_source(started: Live) -> None:
    """The same rows, whether ingest or the sync has written them."""
    started.google.add("lost", ROOT, CODE)
    columns = "SELECT external_id, content_hash, label, source FROM kb.documents ORDER BY 1"
    before = started.connection.execute(columns).fetchall()
    started.connection.execute("TRUNCATE kb.documents CASCADE")

    source = DriveSource(started.google.drive(), FOLDERS)
    report = ingest(started.connection, source, FakeEmbedder(), SOURCE)

    assert started.connection.execute(columns).fetchall() == before
    assert [item.external_id for item in report.changes.refused] == ["lost"]


# The live database


def test_app_user_cannot_see_the_state_of_the_sync(live_settings: MigrationSettings) -> None:
    with connect_as_admin(live_settings) as connection:
        tables = connection.execute(
            "SELECT count(*),"
            " bool_or(has_table_privilege(%(role)s, oid, 'SELECT, INSERT, UPDATE, DELETE')),"
            " has_schema_privilege(%(role)s, 'sync', 'USAGE') FROM pg_class"
            " WHERE relnamespace = 'sync'::regnamespace AND relkind = 'r'",
            {"role": APP_ROLE},
        ).fetchone()
    assert tables == (4, False, False)


def test_live_copy_never_uses_the_main_database() -> None:
    with pytest.raises(ValueError, match="of its own"):
        prepare_database(MigrationSettings().db_name)
