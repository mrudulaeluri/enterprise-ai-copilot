"""What the syncs of Google Drive and Slack have in common.

Both keep their rows in one database, copilot_live. Every statement here names the source, so a
sync can only touch its own rows.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import NoReturn

from psycopg import Connection, sql

from copilot.config import MigrationSettings
from copilot.database import connect_as_admin
from copilot.migrate import apply_migrations, bootstrap, copy_label_rules
from copilot.permissions import load_permissions

logger = logging.getLogger(__name__)

# Not a label of permissions.yaml, so no role may read it and both locks hide the row.
WITHHELD = "withheld"

# Each source has its own number, so both syncs can run, but never the same one twice.
_LOCKS = {"drive": 7_310_301, "slack": 7_310_302}
_WORDS = {"drive": ("File", "documents of Drive"), "slack": ("Slack", "conversations of Slack")}


class AccessLostError(Exception):
    """A source suddenly shows nothing. All of its rows have been withheld."""


class AlreadyRunningError(Exception):
    """Another sync holds the lock of this source in this database."""


class StoppedError(Exception):
    """The program was asked to stop. It is raised between two steps, like a crash there."""


def go_on() -> None:
    """The default for programs that nobody asks to stop."""


type Interrupt = Callable[[], None]


@dataclass(frozen=True, slots=True)
class Seen:
    """When a change happened, as the source says, and when it was noticed."""

    happened: datetime | None
    noticed: datetime


class LiveRows:
    """The rows of one source. The connection needs the admin user.

    Every change is recorded in the transaction that makes it, so one never exists without the
    other. The caller opens the transaction.
    """

    def __init__(self, connection: Connection, source: str) -> None:
        taken = connection.execute("SELECT pg_try_advisory_lock(%s)", (_LOCKS[source],)).fetchone()
        if taken != (True,):
            raise AlreadyRunningError(f"another sync of {source} is running on this database")
        self._connection = connection
        self._source = source

    def remove(self, external_id: str, label: str, seen: Seen) -> None:
        # The foreign keys delete everything that belongs to the row.
        self._connection.execute(
            "DELETE FROM kb.documents WHERE external_id = %s AND source = %s",
            (external_id, self._source),
        )
        self.record("removed", external_id, label, None, seen)

    def relabel(self, external_id: str, old: str, new: str, seen: Seen) -> None:
        # The foreign key passes the label on to the chunks.
        self._connection.execute(
            "UPDATE kb.documents SET label = %s WHERE external_id = %s AND source = %s",
            (new, external_id, self._source),
        )
        self.record("withheld" if new == WITHHELD else "relabeled", external_id, old, new, seen)

    def record(
        self, action: str, external_id: str, old: str | None, new: str | None, seen: Seen
    ) -> None:
        self._connection.execute(
            """
            INSERT INTO sync.events (source, external_id, action, old_label, new_label,
                                     happened_at, noticed_at, done_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, clock_timestamp())
            """,
            (self._source, external_id, action, old, new, seen.happened, seen.noticed),
        )
        one = _WORDS[self._source][0]
        logger.info("%s %s: %s, label %s to %s", one, external_id, action, old, new)

    def withhold_everything(self, reason: str) -> NoReturn:
        """Make all rows of the source unsearchable in one step, and stop its sync."""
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
                {"source": self._source, "withheld": WITHHELD, "now": datetime.now(UTC)},
            ).rowcount
        many = _WORDS[self._source][1]
        raise AccessLostError(f"{reason}. {rows} {many} were made unsearchable")

    def now(self) -> datetime:
        """The time of the database, because search compares with that clock."""
        row = self._connection.execute("SELECT clock_timestamp()").fetchone()
        assert row is not None  # noqa: S101
        moment: datetime = row[0]
        return moment

    def save_checked(self, started: datetime) -> None:
        """All labels and removals are settled as they were at this time, taken from now().

        Search leaves the source out if this is more than 15 minutes ago. So call it only after a
        complete check in which nothing failed.
        """
        self._connection.execute(
            """
            INSERT INTO kb.source_checks (source, checked_at) VALUES (%s, %s)
            ON CONFLICT (source) DO UPDATE SET checked_at = EXCLUDED.checked_at
            """,
            (self._source, started),
        )

    def save_compared(self, started: datetime) -> None:
        """The last step of a complete comparison, when every difference is stored."""
        self._connection.execute(
            """
            INSERT INTO sync.comparisons (source, compared_at) VALUES (%s, %s)
            ON CONFLICT (source) DO UPDATE SET compared_at = EXCLUDED.compared_at
            """,
            (self._source, started),
        )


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
        # Known from the start, so search can say that they are missing.
        connection.execute(
            "INSERT INTO kb.source_checks (source) SELECT unnest(%s::text[])"
            " ON CONFLICT DO NOTHING",
            (list(_LOCKS),),
        )
    return settings
