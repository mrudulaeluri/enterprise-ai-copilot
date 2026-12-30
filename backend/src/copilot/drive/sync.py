"""Keeps the live copy of Google Drive up to date.

Run with: make sync

Every round has the same order, and it is what makes the sync safe:

1. Read what has changed. Every few minutes, and whenever a folder changed, also compare the
   complete list of files with the index.
2. Settle the label of each file that could be different. Files that lost their label are
   removed, and new labels are stored. No text is fetched before this is done.
3. Fetch new texts, one after the other, until it is time for the next round.
4. Save the position in Drive's list of changes, but only if nothing is left to fetch.

A list only names the files to look at. What happens to a file that is already searchable is
decided by reading that file and its folders directly, so an outdated list removes nothing.

The logs contain file IDs, never a title or a text.
"""

import logging
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from typing import NoReturn

from psycopg import Connection, sql

from copilot.chunking import CHUNKING_VERSION
from copilot.config import DriveSettings, MigrationSettings
from copilot.database import connect_as_admin
from copilot.drive.api import Change, Drive, DriveError, DriveFile
from copilot.drive.folders import FolderError, Place, TopFolders, find_place
from copilot.drive.markdown import MARKDOWN_VERSION
from copilot.drive.source import SOURCE, as_document, http_client, open_reader
from copilot.drive.tokens import SignInError
from copilot.embeddings import E5Embedder, Embedder
from copilot.ingest import document_entry, store_entries
from copilot.migrate import apply_migrations, bootstrap, copy_label_rules
from copilot.permissions import load_permissions

logger = logging.getLogger(__name__)

POLL_SECONDS = 30
COMPARE_SECONDS = 240

# Not a label of permissions.yaml, so no role may read it and both locks hide the row.
WITHHELD = "withheld"

_LOCK = 7_310_301  # Held for as long as a sync runs.


class AccessLostError(Exception):
    """Drive suddenly shows nothing. All rows of Drive have been withheld."""


class AlreadyRunningError(Exception):
    """Another sync holds the lock of this database."""


@dataclass(frozen=True, slots=True)
class _Row:
    """What the index knows about a file."""

    label: str
    title: str
    path: str
    modified: datetime
    version: int
    made_with: str


@dataclass(frozen=True, slots=True)
class _Seen:
    """A file that needs a look, and when the change happened and was noticed."""

    happened: datetime | None
    noticed: datetime


@dataclass(frozen=True, slots=True)
class _Job:
    """A text to fetch."""

    file: DriveFile
    place: Place
    seen: _Seen


class DriveSync:
    """One sync of Drive into one database. The connection needs the admin user."""

    def __init__(
        self, connection: Connection, drive: Drive, folders: TopFolders, embedder: Embedder
    ) -> None:
        taken = connection.execute("SELECT pg_try_advisory_lock(%s)", (_LOCK,)).fetchone()
        if taken != (True,):
            raise AlreadyRunningError("another sync is running on this database")
        self._connection = connection
        self._drive = drive
        self._folders = folders
        self._embedder = embedder
        self._made_with = (
            f"{embedder.model}, {embedder.max_tokens} tokens, "
            f"chunks {CHUNKING_VERSION}, markdown {MARKDOWN_VERSION}"
        )
        # How far this process has read. It can be ahead of the saved position.
        self._position = self._saved_position()
        self._jobs: dict[str, _Job] = {}
        self._reported: dict[str, str] = {}

    @property
    def waiting(self) -> int:
        """How many texts still have to be fetched."""
        return len(self._jobs)

    # Steps 1 and 2: labels and removals

    def check(self, *, compare: bool = False) -> None:
        """Read the changes and settle every label. compare also looks at the complete list."""
        changes: list[Change] = []
        position = self._position
        if position is not None:
            try:
                changes, position = self._drive.changes(position)
            except DriveError as error:
                if error.status not in (400, 404, 410):
                    raise
                logger.warning("Drive does not know the saved position, comparing everything")
                position = None
        if position is None:
            # Taken before the list is read, so nothing falls between the two.
            position, compare = self._drive.start_position(), True
        noticed = datetime.now(UTC)
        self._require_root()

        rows = self._rows()
        seen = {change.file_id: _Seen(change.time, noticed) for change in changes}
        # A deleted folder comes without a type, so every unknown ID could be one.
        folders = [
            change
            for change in changes
            if (change.file.is_folder if change.file else change.file_id not in rows)
        ]
        listed: dict[str, DriveFile] = {}
        if compare or folders:
            listed = {file.id: file for file in self._complete_list(bool(rows))}
            # If a folder is moved, Drive reports only the folder and none of the files in it.
            happened = min((change.time for change in folders), default=None)
            for file_id in self._differences(rows, listed, {c.file_id for c in folders}):
                seen.setdefault(file_id, _Seen(happened, noticed))

        reported = {change.file_id: change.file for change in changes}
        folder = self._fresh_folders()
        problems = []
        for file_id, when in seen.items():
            try:
                if file_id in rows:
                    file = self._drive.get(file_id)
                else:
                    # Nobody can find it yet, and step 3 reads it again before it is stored.
                    file = reported.get(file_id) or listed.get(file_id)
                self._settle(file_id, file, when, folder)
            except DriveError as error:
                # An error says nothing about the file, and the other labels still count.
                logger.error("File %s could not be checked: %s", file_id, error)
                problems.append(error)
        if problems:
            raise problems[0]  # The position stays, so the next round reads this again.
        self._position = position

    def _require_root(self) -> None:
        root = self._drive.get(self._folders.root)
        if root is None or root.trashed:
            self._withhold_everything("the root folder is gone or no longer shared")

    def _complete_list(self, has_rows: bool) -> list[DriveFile]:
        listed = self._drive.list_files("trashed = false")
        if has_rows and not any(file.is_document for file in listed):
            self._withhold_everything("the complete list of files is empty")
        return listed

    def _withhold_everything(self, reason: str) -> NoReturn:
        now = datetime.now(UTC)
        with self._connection.transaction():
            rows = self._connection.execute(
                """
                WITH old AS (
                    SELECT external_id, label FROM kb.documents
                    WHERE source = %(source)s AND label <> %(withheld)s FOR UPDATE
                ), changed AS (
                    UPDATE kb.documents d SET label = %(withheld)s
                    FROM old WHERE d.external_id = old.external_id
                    RETURNING d.external_id, old.label
                )
                INSERT INTO sync.events
                    (source, external_id, action, old_label, new_label, noticed_at, done_at)
                SELECT %(source)s, external_id, 'withheld', label, %(withheld)s, %(now)s,
                       clock_timestamp()
                FROM changed
                """,
                {"source": SOURCE, "withheld": WITHHELD, "now": now},
            ).rowcount
        raise AccessLostError(f"{reason}. {rows} documents of Drive were made unsearchable")

    def _differences(
        self, rows: dict[str, _Row], listed: dict[str, DriveFile], changed_folders: set[str]
    ) -> list[str]:
        """The files that the index and the list do not agree about."""

        @cache
        def folder(file_id: str) -> DriveFile | None:
            # The list may be a little behind for a folder that has just been changed.
            if file_id in listed and file_id not in changed_folders:
                return listed[file_id]
            return self._drive.get(file_id)

        different = [file_id for file_id in rows if file_id not in listed]
        for file in listed.values():
            if file.is_folder:
                continue
            row = rows.get(file.id)
            place = find_place(file, self._folders, folder)
            if not file.is_document or place.label is None:
                self._report(file, place)
                if row is not None:
                    different.append(file.id)
            elif row is None or not self._is_current(row, file, place):
                different.append(file.id)
        return different

    def _fresh_folders(self) -> Callable[[str], DriveFile | None]:
        """Reads each folder from Drive, but only once for the files that are settled together."""
        return cache(self._drive.get)

    def _settle(
        self,
        file_id: str,
        file: DriveFile | None,
        seen: _Seen,
        folder: Callable[[str], DriveFile | None],
    ) -> bool:
        """Store the label or remove the file. Returns whether its text has to be fetched."""
        place = find_place(file, self._folders, folder) if file else Place(None)
        with self._connection.transaction():
            row = self._row(file_id)
            if file is None or not file.is_document or place.label is None:
                self._jobs.pop(file_id, None)
                if file is not None and not file.is_folder:
                    self._report(file, place)
                if row is not None:
                    self._remove(file_id, row, seen)
                return False
            self._reported.pop(file_id, None)
            if row is not None and row.label != place.label:
                # A new label must never open an old text. Somebody may have taken a secret out
                # of the file and then moved it, so an edited file waits for its new text.
                label = place.label if row.modified == file.modified else WITHHELD
                if row.label != label:
                    self._relabel(file_id, row, label, seen)
            if row is not None and self._is_current(row, file, place):
                self._jobs.pop(file_id, None)
                return False
        earlier = self._jobs.get(file_id)
        self._jobs[file_id] = _Job(file, place, earlier.seen if earlier else seen)
        return True

    def _remove(self, file_id: str, row: _Row, seen: _Seen) -> None:
        # The foreign keys delete the chunks and the version along with it.
        self._connection.execute(
            "DELETE FROM kb.documents WHERE external_id = %s AND source = %s", (file_id, SOURCE)
        )
        self._record("removed", file_id, row.label, None, seen)

    def _relabel(self, file_id: str, row: _Row, label: str, seen: _Seen) -> None:
        # The foreign key passes the label on to the chunks.
        self._connection.execute(
            "UPDATE kb.documents SET label = %s WHERE external_id = %s AND source = %s",
            (label, file_id, SOURCE),
        )
        action = "withheld" if label == WITHHELD else "relabeled"
        self._record(action, file_id, row.label, label, seen)

    # Step 3: texts

    def fetch(self, *, until: float | None = None) -> None:
        """Fetch the texts that are waiting. until is a time of time.monotonic()."""
        for file_id in list(self._jobs):
            if until is not None and time.monotonic() >= until:
                break
            try:
                self._fetch(file_id)
            except DriveError as error:
                # It stays in the list, and the position is not saved before it is done.
                logger.error("The text of file %s could not be fetched: %s", file_id, error)
        if not self._jobs:
            self._save_position()

    def _fetch(self, file_id: str) -> None:
        for _ in range(3):
            job = self._jobs[file_id]
            try:
                text = self._drive.export_markdown(file_id, tries=2)
            except DriveError as error:
                if error.is_temporary:
                    raise
                text = None
                logger.error("SKIPPED: file %s has no readable text: %s", file_id, error)
            # The file may have been moved or edited while its text was on the way.
            file = self._drive.get(file_id)
            if not self._settle(file_id, file, job.seen, self._fresh_folders()):
                return
            now = self._jobs[file_id]
            if now.file != job.file or now.place != job.place:
                continue
            if text is None:
                self._give_up(file_id, job.seen)
            else:
                self._store(job, text)
            del self._jobs[file_id]
            return
        logger.warning("File %s keeps changing, it is tried again later", file_id)

    def _give_up(self, file_id: str, seen: _Seen) -> None:
        """An outdated text of a file that cannot be read any more is not kept."""
        with self._connection.transaction():
            row = self._row(file_id)
            if row is not None:
                self._remove(file_id, row, seen)

    def _store(self, job: _Job, text: str) -> None:
        file, label = job.file, job.place.label
        assert label is not None  # noqa: S101
        entry = document_entry(as_document(file, job.place, text), label)
        with self._connection.transaction():
            row = self._row(file.id)
            before = self._chunk_ids(file.id)
            # The same row is not written again. Only the version of the file is new then.
            same = self._connection.execute(
                "SELECT 1 FROM kb.documents WHERE external_id = %s AND content_hash = %s"
                " AND label = %s",
                (file.id, entry.content_hash(self._embedder), label),
            ).fetchone()
            if same is None:
                store_entries(self._connection, [entry], self._embedder, SOURCE)
            self._connection.execute(
                """
                INSERT INTO sync.files (external_id, version, made_with) VALUES (%s, %s, %s)
                ON CONFLICT (external_id) DO UPDATE
                    SET version = EXCLUDED.version, made_with = EXCLUDED.made_with
                """,
                (file.id, file.version, self._made_with),
            )
            if row is None:
                self._record("added", file.id, None, label, job.seen)
            elif same is None:
                visible = row.title != file.name or before != self._chunk_ids(file.id)
                action = "edited" if visible or row.label == WITHHELD else "details"
                self._record(action, file.id, row.label, label, job.seen)

    # Step 4: the position

    def _saved_position(self) -> str | None:
        row = self._connection.execute(
            "SELECT position FROM sync.positions WHERE source = %s", (SOURCE,)
        ).fetchone()
        return row[0] if row else None

    def _save_position(self) -> None:
        if self._position is None or self._position == self._saved_position():
            return
        self._connection.execute(
            """
            INSERT INTO sync.positions (source, position) VALUES (%s, %s)
            ON CONFLICT (source) DO UPDATE SET position = EXCLUDED.position, saved_at = now()
            """,
            (SOURCE, self._position),
        )

    # The index

    def _is_current(self, row: _Row, file: DriveFile, place: Place) -> bool:
        return (
            row.label == place.label
            and row.version == file.version
            and row.modified == file.modified
            and row.title == file.name
            and row.path == place.path
            and row.made_with == self._made_with
        )

    _ROWS = """
        SELECT d.external_id, d.label, d.title, d.container, d.updated_at,
               coalesce(f.version, 0), coalesce(f.made_with, '')
        FROM kb.documents d LEFT JOIN sync.files f USING (external_id)
        WHERE d.source = %(source)s AND (%(id)s::text IS NULL OR d.external_id = %(id)s)
    """

    def _rows(self) -> dict[str, _Row]:
        rows = self._connection.execute(self._ROWS, {"source": SOURCE, "id": None})
        return {file_id: _Row(*values) for file_id, *values in rows}

    def _row(self, file_id: str) -> _Row | None:
        row = self._connection.execute(self._ROWS, {"source": SOURCE, "id": file_id}).fetchone()
        return _Row(*row[1:]) if row else None

    def _chunk_ids(self, file_id: str) -> set[str]:
        rows = self._connection.execute(
            "SELECT id FROM kb.chunks WHERE document_id = %s", (file_id,)
        )
        return {row[0] for row in rows}

    def _record(
        self, action: str, file_id: str, old: str | None, new: str | None, seen: _Seen
    ) -> None:
        """Part of the transaction that makes the change, so one never exists without the other."""
        self._connection.execute(
            """
            INSERT INTO sync.events (source, external_id, action, old_label, new_label,
                                     happened_at, noticed_at, done_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, clock_timestamp())
            """,
            (SOURCE, file_id, action, old, new, seen.happened, seen.noticed),
        )
        logger.info("File %s: %s, label %s to %s", file_id, action, old, new)

    def _report(self, file: DriveFile, place: Place) -> None:
        """Say once why nobody can find a file."""
        problem = place.problem if file.is_document else f"is a {file.mime_type}"
        if self._reported.get(file.id) != problem:
            self._reported[file.id] = problem
            logger.warning("NOT SEARCHABLE: file %s %s", file.id, problem)


def run(
    sync: DriveSync,
    *,
    rounds: int | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Check every 30 seconds, and compare everything every 4 minutes."""
    next_compare = clock()
    done = 0
    while rounds is None or done < rounds:
        started = clock()
        try:
            compare = started >= next_compare
            sync.check(compare=compare)
            if compare:
                next_compare = started + COMPARE_SECONDS
            sync.fetch(until=started + POLL_SECONDS)
        except (DriveError, SignInError) as error:
            logger.error("This round failed and is repeated, nothing was removed: %s", error)
        done += 1
        sleep(max(started + POLL_SECONDS - clock(), 0))


def prepare_database(name: str) -> MigrationSettings:
    """Create the live database if needed, with the same migrations, rules and locks."""
    main = MigrationSettings()
    if name == main.db_name:
        raise ValueError("the live copy needs a database of its own")
    settings = MigrationSettings(db_name=name)
    with connect_as_admin(main) as connection:
        found = connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
        if found.fetchone() is None:
            connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    bootstrap(settings)
    apply_migrations(settings)
    with connect_as_admin(settings) as connection:
        copy_label_rules(connection, load_permissions())
    return settings


def main() -> int:
    drive_settings = DriveSettings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # These would log every address, which contains IDs.
    for name in ("httpx2", "httpcore2", "alembic", "sentence_transformers"):
        logging.getLogger(name).setLevel(logging.WARNING)
    embedder = E5Embedder()
    embedder.embed(["warm up"])  # Loading the model takes some seconds.
    try:
        with http_client() as http:
            drive, folders = open_reader(drive_settings, http)
            settings = prepare_database(drive_settings.live_db_name)
            with connect_as_admin(settings) as connection:
                sync = DriveSync(connection, drive, folders, embedder)
                logger.info("Syncing Drive into %s, stop with Ctrl+C", settings.db_name)
                run(sync)
    except AccessLostError as error:
        logger.critical("SYNC STOPPED: %s", error)
        logger.critical("Check that the root folder is shared with the reader, then start again")
        return 1
    except (AlreadyRunningError, FolderError, SignInError) as error:
        logger.error("The sync cannot run: %s", error)
        return 1
    except KeyboardInterrupt:
        logger.info("Stopped. The next start continues here")
    return 0


if __name__ == "__main__":
    sys.exit(main())
