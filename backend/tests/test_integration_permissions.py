"""Integration tests for who can read what. Start the local stack with "make up" first.

Some tests read the index of the stack, and once more a database that both syncs have filled with
all documents from a fake Google Drive and all messages from a fake Slack. Those that need their own
texts or other rules create a separate database on the same server and drop it at the end. The tests
of the two locks also run on texts that came through the syncs.
"""

import asyncio
import secrets
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from fake_drive import FOLDERS, FakeDrive, top
from fake_slack import FakeSlack
from fakes import FakeEmbedder, FakeSource, document, message
from psycopg import Connection, errors, sql
from psycopg_pool import AsyncConnectionPool

from copilot import search as search_module
from copilot.config import APP_ROLE, MigrationSettings, Settings
from copilot.database import DatabasePool, connect_as_admin, create_pool
from copilot.drive.sync import DriveSync
from copilot.embeddings import MODEL, REVISION
from copilot.ingest import Report, ingest
from copilot.live import prepare_database
from copilot.migrate import apply_migrations, bootstrap, copy_label_rules
from copilot.permissions import Permissions, UnknownRoleError, load_permissions
from copilot.search import SearchResult, SearchResults, search
from copilot.slack.channels import SavedChannel, SavedChannels
from copilot.slack.sync import SlackSync
from evaluation.leak_checker import known_sources
from evaluation.live_copy import as_in_drive, check_live_copy, live_settings
from evaluation.permissions_answer import StaleSourceError, search_for_roles
from evaluation.recall import RecallError
from larkfield import slack_seed
from larkfield.drive_seed import Seeder
from larkfield.load import Larkfield

pytestmark = pytest.mark.integration

RULES = load_permissions()
ROLES = RULES.roles
TABLES = ["documents", "chunks"]
EVERYTHING = 100_000  # more results than there are chunks
SET_ROLE = "SELECT set_config('copilot.role', %s, true)"


def connect_as_app(settings: Settings) -> Connection:
    return psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=APP_ROLE,
        password=settings.db_app_password.get_secret_value(),
        connect_timeout=5,
        autocommit=True,
    )


@pytest.fixture(scope="module")
def filled_by_both_syncs(larkfield: Larkfield) -> Iterator[MigrationSettings]:
    """Everything, uploaded to a fake Drive and a fake Slack and synced into one new database."""
    name = f"permission_test_{secrets.token_hex(4)}"
    google = FakeDrive()
    google.items.clear()
    folders = Seeder(google.drive(), lambda _: None).seed(
        larkfield.content.documents, "reader@example.com"
    )
    slack = FakeSlack()
    seeder = slack.slack("seeder-token")
    saved = slack_seed.Seeder(
        seeder,
        seeder.identity(),
        slack.slack().identity(),
        save=lambda _: None,
        sleep=lambda _: None,
    ).seed(larkfield.content.channels, larkfield.content.messages)
    try:
        settings = prepare_database(name)
        with connect_as_admin(settings) as connection:
            embedder = FakeEmbedder(max_tokens=256, model=f"{MODEL}@{REVISION}")
            sync = DriveSync(connection, google.drive(), folders, embedder)
            sync.check()
            sync.fetch()
            now = [0.0]

            def sleep(seconds: float) -> None:
                now[0] += seconds

            SlackSync(
                connection, slack.slack(), saved, embedder, clock=lambda: now[0], sleep=sleep
            ).compare()
        yield settings
    finally:
        with connect_as_admin(MigrationSettings()) as connection:
            connection.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
            )


@pytest.fixture(params=["stack", "live"])
def index(request: pytest.FixtureRequest) -> MigrationSettings:
    """Every test that reads a complete index runs on both."""
    if request.param == "live":
        settings: MigrationSettings = request.getfixturevalue("filled_by_both_syncs")
        return settings
    return MigrationSettings()


@pytest.fixture
def admin(index: MigrationSettings) -> Iterator[Connection]:
    with connect_as_admin(index) as connection:
        yield connection


@pytest.fixture
def app(index: MigrationSettings) -> Iterator[Connection]:
    """A connection as copilot_app, the user the API connects as."""
    with connect_as_app(index) as connection:
        yield connection


@pytest.fixture(scope="module")
def own_settings() -> Iterator[MigrationSettings]:
    """A new database with the migrations and the rules, but without texts."""
    name = f"permission_test_{secrets.token_hex(4)}"
    settings = MigrationSettings(db_name=name)
    with connect_as_admin(MigrationSettings()) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            bootstrap(settings)
            apply_migrations(settings)
            yield settings
        finally:
            connection.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
            )


@dataclass(frozen=True)
class Company:
    """A small company in a database of its own."""

    settings: MigrationSettings
    admin: Connection

    def ingest(self, source: FakeSource, embedder: FakeEmbedder | None = None) -> Report:
        return ingest(self.admin, source, embedder or FakeEmbedder())

    def search(self, role: str, question: str, k: int = 5) -> list[SearchResult]:
        return with_pool(
            self.settings, lambda pool: search(pool, FakeEmbedder(), question, role=role, k=k)
        )


@dataclass(frozen=True)
class CompanyInDrive(Company):
    """The same, but the documents take the way through Google Drive and the sync."""

    def ingest(self, source: FakeSource, embedder: FakeEmbedder | None = None) -> Any:
        assert not source.chat
        google = FakeDrive()
        for item in source.files:
            assert item.label is not None
            google.add(item.external_id, top(item.label), item.text, item.title)
        self.admin.execute("DELETE FROM sync.positions")
        sync = DriveSync(self.admin, google.drive(), FOLDERS, embedder or FakeEmbedder())
        sync.check()
        sync.fetch()
        stored = self.admin.execute("SELECT external_id, source FROM kb.documents").fetchall()
        assert set(stored) == {(item.external_id, "drive") for item in source.files}


@pytest.fixture
def company(own_settings: MigrationSettings, request: pytest.FixtureRequest) -> Iterator[Company]:
    kinds = {"files": Company, "drive": CompanyInDrive, "live": CompanyInDriveAndSlack}
    kind = kinds[getattr(request, "param", "files")]
    with connect_as_admin(own_settings) as connection:
        connection.execute("DELETE FROM kb.documents")
        copy_label_rules(connection, RULES)
        yield kind(own_settings, connection)


@dataclass(frozen=True)
class CompanyInDriveAndSlack(CompanyInDrive):
    """Every document in Drive, and next to it the same text as a message in Slack."""

    def ingest(self, source: FakeSource, embedder: FakeEmbedder | None = None) -> Any:
        super().ingest(source, embedder)
        slack = FakeSlack()
        channels = {}
        for number, label in enumerate(RULES.labels):
            channel_id = slack.add_channel(f"C{number}", label, label not in PUBLIC)
            channels[channel_id] = SavedChannel(label, label not in PUBLIC, label)
            for item in source.files:
                if item.label == label:
                    slack.say(channel_id, item.text)
        saved = SavedChannels("TWORKSPACE", "BSEEDER", channels)
        SlackSync(self.admin, slack.slack(), saved, FakeEmbedder()).compare()


PUBLIC = ("general", "operations")

both_ways = pytest.mark.parametrize("company", ["files", "drive"], indirect=True)


def with_pool[T](settings: Settings, work: Callable[[DatabasePool], Awaitable[T]]) -> T:
    """Do something with the pool of the API, which connects as copilot_app."""

    async def run() -> T:
        async with create_pool(settings) as pool:
            return await work(pool)

    return asyncio.run(run())


def with_admin_pool[T](
    settings: MigrationSettings, work: Callable[[DatabasePool], Awaitable[T]]
) -> T:
    """The same with a user that row-level security does not apply to."""

    async def run() -> T:
        pool: DatabasePool = AsyncConnectionPool(
            kwargs={
                "host": settings.db_host,
                "port": settings.db_port,
                "dbname": settings.db_name,
                "user": settings.db_admin_user,
                "password": settings.db_admin_password.get_secret_value(),
            },
            min_size=1,
            open=False,
        )
        async with pool:
            return await work(pool)

    return asyncio.run(run())


def remove_lock_1(monkeypatch: pytest.MonkeyPatch) -> None:
    query = search_module._SEARCH
    assert query.count(search_module._MAY_READ) == 1
    without = query.replace(search_module._MAY_READ, "%(role)s::text IS NOT NULL")
    monkeypatch.setattr(search_module, "_SEARCH", without)


def one_per_label(text: str = "The gate code is written here.") -> list[Any]:
    """A document for each label, and all of them are equally close to a question."""
    return [document(f"d-{label}", text, "Gate", label) for label in RULES.labels]


def ids(results: list[SearchResult]) -> set[str]:
    return {result.document_id for result in results}


def allowed_ids(role: str) -> set[str]:
    return {f"d-{label}" for label in RULES.readable_labels(role)}


# The matrix, on the index of the stack


def rows_per_label(connection: Connection, table: str) -> dict[str, int]:
    query = sql.SQL("SELECT label, count(*) FROM {} GROUP BY label")
    return dict(connection.execute(query.format(sql.Identifier("kb", table))).fetchall())


@pytest.mark.parametrize("table", TABLES)
def test_index_has_rows_with_every_label(
    index: MigrationSettings, admin: Connection, larkfield: Larkfield, table: str
) -> None:
    """Otherwise the next test could pass with an empty index."""
    counts = rows_per_label(admin, table)

    assert set(counts) == set(RULES.labels)
    for label in RULES.labels:
        documents = sum(d.label == label for d in larkfield.content.documents)
        assert documents > 0
        assert counts[label] > documents  # Conversations and sections come on top.
        if index.db_name != MigrationSettings().db_name:
            sources = admin.execute(
                "SELECT source, count(*) FROM kb.documents WHERE label = %s GROUP BY 1", (label,)
            )
            by_source: dict[str, int] = dict(sources.fetchall())
            assert by_source["drive"] == documents and by_source["slack"] > 0


def test_practice_run_accepts_the_live_copy_only_with_our_texts(
    filled_by_both_syncs: MigrationSettings, larkfield: Larkfield
) -> None:
    """The leak checker knows no other texts, so it could not judge a prompt that has one."""
    embedder = FakeEmbedder(max_tokens=256, model=f"{MODEL}@{REVISION}")
    sources = known_sources(as_in_drive(larkfield), embedder)
    with connect_as_admin(filled_by_both_syncs) as connection:
        check_live_copy(connection, sources)
        with connection.transaction(force_rollback=True):
            connection.execute(
                "UPDATE kb.chunks SET text = 'Something else'"
                " WHERE id = (SELECT max(id) FROM kb.chunks)"
            )
            with pytest.raises(RecallError, match="1 are unknown and 1 missing"):
                check_live_copy(connection, sources)
            connection.execute("DELETE FROM sync.comparisons WHERE source = 'drive'")
            with pytest.raises(RecallError, match="not been compared"):
                check_live_copy(connection, sources)
    with pytest.raises(RecallError, match="not the live copy"):
        live_settings("copilot")


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("role", ROLES)
def test_plain_select_returns_what_the_matrix_allows(
    admin: Connection, app: Connection, role: str, table: str
) -> None:
    everything = rows_per_label(admin, table)
    expected = {label: n for label, n in everything.items() if RULES.can_read(role, label)}
    assert 0 < sum(expected.values()) < sum(everything.values())

    with app.transaction():
        app.execute(SET_ROLE, (role,))
        seen = rows_per_label(app, table)
        total = app.execute(
            sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("kb", table))
        ).fetchone()

    for label in RULES.labels:
        assert seen.get(label, 0) == expected.get(label, 0), label
    assert total == (sum(expected.values()),)


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("role", [None, "", "boss", "Manager", "manager ", "copilot_admin", "%"])
def test_no_role_or_an_unknown_one_sees_nothing(
    app: Connection, role: str | None, table: str
) -> None:
    with app.transaction():
        if role is not None:
            app.execute(SET_ROLE, (role,))
        assert rows_per_label(app, table) == {}


@pytest.mark.parametrize("role", ROLES)
def test_search_finds_exactly_the_allowed_chunks(
    index: MigrationSettings, admin: Connection, role: str
) -> None:
    """The vectors are made up, but the texts, the labels and the search are the real ones."""
    embedder = FakeEmbedder(model=f"{MODEL}@{REVISION}")
    rows = admin.execute("SELECT id, label FROM kb.chunks").fetchall()
    expected = {name for name, label in rows if RULES.can_read(role, label)}

    results = with_pool(
        index, lambda pool: search(pool, embedder, "salary", role=role, k=EVERYTHING)
    )

    assert 0 < len(expected) < len(rows)
    assert len(results) == len(expected)
    assert {result.chunk_id for result in results} == expected


@pytest.mark.parametrize("role", ROLES)
def test_names_and_counts_reveal_nothing(admin: Connection, app: Connection, role: str) -> None:
    """Titles, folders and headings are as secret as the text."""
    names = {"documents": ["title", "container", "authors"], "chunks": ["heading"]}
    for table, columns in names.items():
        for column in columns:
            query = sql.SQL("SELECT label, {}::text FROM {}").format(
                sql.Identifier(column), sql.Identifier("kb", table)
            )
            stored = admin.execute(query).fetchall()
            allowed = {value for label, value in stored if RULES.can_read(role, label)}
            with app.transaction():
                app.execute(SET_ROLE, (role,))
                seen = {value for _, value in app.execute(query).fetchall()}
            assert seen == allowed
            if column in ("title", "container"):
                assert {value for _, value in stored} - seen, "nothing was hidden"


@both_ways
def test_restricted_sources_do_not_change_what_others_get(company: Company) -> None:
    """Not the results, not their order or similarity, and not their number."""
    public = [
        document("p1", "## Gate\n\nThe gate code is on the board.\n", "Gate"),
        document("p2", "## Docks\n\nThe docks open at six.\n", "Docks"),
    ]
    company.ingest(FakeSource(public))
    before = company.search("intern", "What is the gate code?", 10)

    secret = document("s1", "## Gate code\n\nThe gate code is 4711.\n", "Gate code", "security")
    company.ingest(FakeSource([*public, secret]))

    assert len(before) == 2
    assert company.search("intern", "What is the gate code?", 10) == before
    assert company.search("intern", "4711 Gate code", 10) != []
    assert ids(company.search("admin", "What is the gate code?", 1)) == {"s1"}


# Two locks


@both_ways
@pytest.mark.parametrize("role", ROLES)
def test_lock_2_is_enough(company: Company, monkeypatch: pytest.MonkeyPatch, role: str) -> None:
    """The filter is gone from the query, and row-level security still hides the rows."""
    company.ingest(FakeSource(one_per_label()))
    remove_lock_1(monkeypatch)

    assert ids(company.search(role, "gate code", 10)) == allowed_ids(role)


@both_ways
@pytest.mark.parametrize("role", ROLES)
def test_lock_1_is_enough(company: Company, role: str) -> None:
    """The user is exempt from row-level security, and the query still filters."""
    company.ingest(FakeSource(one_per_label()))

    results = with_admin_pool(
        company.settings,
        lambda pool: search(pool, FakeEmbedder(), "gate code", role=role, k=10),
    )

    assert ids(results) == allowed_ids(role)


@both_ways
def test_without_both_locks_everything_is_found(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shows that the two tests above really take a lock away."""
    company.ingest(FakeSource(one_per_label()))
    remove_lock_1(monkeypatch)

    results = with_admin_pool(
        company.settings,
        lambda pool: search(pool, FakeEmbedder(), "gate code", role="intern", k=10),
    )

    assert ids(results) == {f"d-{label}" for label in RULES.labels}


@pytest.mark.parametrize("company", ["live"], indirect=True)
@pytest.mark.parametrize("role", ROLES)
def test_each_lock_alone_holds_for_drive_and_slack_together(
    company: Company, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    company.ingest(FakeSource(one_per_label()))
    rows = company.admin.execute("SELECT external_id, label, source FROM kb.documents").fetchall()
    assert {source for _, _, source in rows} == {"drive", "slack"}
    assert len(rows) == 2 * len(RULES.labels)
    allowed = {name for name, label, _ in rows if RULES.can_read(role, label)}

    only_lock_1 = with_admin_pool(
        company.settings,
        lambda pool: search(pool, FakeEmbedder(), "gate code", role=role, k=50),
    )
    remove_lock_1(monkeypatch)
    only_lock_2 = company.search(role, "gate code", 50)
    none = with_admin_pool(
        company.settings,
        lambda pool: search(pool, FakeEmbedder(), "gate code", role=role, k=50),
    )

    assert ids(only_lock_1) == ids(only_lock_2) == allowed
    assert ids(none) == {name for name, _, _ in rows} > allowed


# A live source that nobody has checked lately

LOCKS = ("both", "only the query", "only the database")
FRESH, STALE = "1 minute", "16 minutes"


@pytest.fixture
def two_sources(company: Company) -> Iterator[Company]:
    """The same texts in Drive, in Slack and in the export, with every label."""
    company.ingest(FakeSource(one_per_label()))
    exported = [document(f"e-{label}", "The gate code.", "Gate", label) for label in RULES.labels]
    ingest(company.admin, FakeSource(exported), FakeEmbedder())
    yield company
    company.admin.execute("DELETE FROM kb.source_checks")


in_two_sources = pytest.mark.parametrize("company", ["live"], indirect=True)


def set_age(company: Company, source: str, age: str | None) -> None:
    company.admin.execute(
        "UPDATE kb.source_checks SET checked_at = clock_timestamp() - %s::interval"
        " WHERE source = %s",
        (age, source),
    )


def look(
    company: Company, lock: str, role: str, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict[str, set[str]], tuple[str, ...]]:
    """The labels that a role finds in each source, and what search says was left out."""

    async def work(pool: DatabasePool) -> SearchResults:
        return await search(pool, FakeEmbedder(), "gate code", role=role, k=100)

    with monkeypatch.context() as patch:
        if lock == "only the database":
            query = search_module._SEARCH
            assert query.count(search_module._WAS_CHECKED) == 1
            patch.setattr(
                search_module, "_SEARCH", query.replace(search_module._WAS_CHECKED, "true")
            )
        run = with_admin_pool if lock == "only the query" else with_pool
        results = run(company.settings, work)
    rows = company.admin.execute("SELECT external_id, source, label FROM kb.documents").fetchall()
    where = {name: (source, label) for name, source, label in rows}
    found: dict[str, set[str]] = {}
    for result in results:
        source, label = where[result.document_id]
        found.setdefault(source, set()).add(label)
    return found, results.left_out


@in_two_sources
@pytest.mark.parametrize("lock", LOCKS)
@pytest.mark.parametrize(
    ("age", "is_found"),
    [
        *(("1 second", True), ("14 minutes 50 seconds", True)),
        *(("15 minutes 5 seconds", False), ("3 days", False)),
        *(("-5 seconds", True), ("-15 seconds", False), ("-3 days", False)),  # The future.
        (None, False),  # Never.
    ],
)
def test_live_source_is_only_found_within_15_minutes_of_its_last_check(
    two_sources: Company,
    monkeypatch: pytest.MonkeyPatch,
    lock: str,
    age: str | None,
    is_found: bool,
) -> None:
    for role in ROLES:
        set_age(two_sources, "slack", age)  # Each time, because the age goes on while this runs.
        found, left_out = look(two_sources, lock, role, monkeypatch)
        allowed = set(RULES.readable_labels(role))
        assert found == {
            **{"drive": allowed, "export": allowed},
            **({"slack": allowed} if is_found else {}),
        }
        assert left_out == (() if is_found else ("slack",))


def conditions_on_the_time(company: Company) -> dict[str, str]:
    """The condition of each lock as it is in use, with %(now)s in place of the clock."""
    rows = company.admin.execute(
        "SELECT tablename, qual FROM pg_policies WHERE policyname = 'source_was_checked'"
    ).fetchall()
    found = {"query": search_module._WAS_CHECKED.replace("c.source", "source")}
    found |= {f"policy on {table}": condition for table, condition in rows}
    assert set(found) == {"query", "policy on documents", "policy on chunks"}
    for lock, condition in found.items():
        assert condition.count("statement_timestamp()") == 2, lock
    return {k: v.replace("statement_timestamp()", "%(now)s") for k, v in found.items()}


@in_two_sources
@pytest.mark.parametrize(
    ("age", "is_found"),
    [
        *(("-10.001 seconds", False), ("-10 seconds", True), ("0 seconds", True)),
        *(("15 minutes", True), ("15 minutes 0.001 seconds", False)),
    ],
)
def test_edges_of_each_lock_are_exact(two_sources: Company, age: str, is_found: bool) -> None:
    """With a fixed time in place of the clock, because a real clock moves and may jump."""
    now = datetime(2026, 12, 15, 12, tzinfo=UTC)
    two_sources.admin.execute(
        "UPDATE kb.source_checks SET checked_at = %s - %s::interval WHERE source = 'slack'",
        (now, age),
    )
    for lock, condition in conditions_on_the_time(two_sources).items():
        query = f"SELECT {condition} FROM (VALUES ('slack')) AS one (source)"  # noqa: S608
        row = two_sources.admin.execute(query.encode(), {"now": now}).fetchone()
        assert row == (is_found,), lock

    left_out = search_module._LEFT_OUT
    assert left_out.count("statement_timestamp()") == 2
    query = left_out.replace("statement_timestamp()", "%(now)s")
    named = {name for (name,) in two_sources.admin.execute(query.encode(), {"now": now})}
    assert ("slack" in named) is not is_found


@in_two_sources
def test_without_both_locks_a_stale_source_is_found(
    two_sources: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shows that the test above really takes a lock away."""
    set_age(two_sources, "slack", STALE)
    query = search_module._SEARCH.replace(search_module._WAS_CHECKED, "true")
    monkeypatch.setattr(search_module, "_SEARCH", query)

    results = with_admin_pool(
        two_sources.settings,
        lambda pool: search(pool, FakeEmbedder(), "gate code", role="manager", k=100),
    )

    assert len(results) == 3 * len(RULES.readable_labels("manager"))


@in_two_sources
@pytest.mark.parametrize("lock", LOCKS)
def test_source_without_a_row_for_its_time_is_never_found(
    two_sources: Company, monkeypatch: pytest.MonkeyPatch, lock: str
) -> None:
    two_sources.admin.execute("DELETE FROM kb.source_checks WHERE source = 'drive'")

    for role in ROLES:
        assert set(look(two_sources, lock, role, monkeypatch)[0]) == {"slack", "export"}


@in_two_sources
@pytest.mark.parametrize("lock", LOCKS)
def test_sources_go_and_come_back_one_by_one(
    two_sources: Company, monkeypatch: pytest.MonkeyPatch, lock: str
) -> None:
    def sources() -> tuple[set[str], tuple[str, ...]]:
        found, left_out = look(two_sources, lock, "manager", monkeypatch)
        return set(found), left_out

    set_age(two_sources, "drive", STALE)
    assert sources() == ({"slack", "export"}, ("drive",))
    set_age(two_sources, "slack", STALE)
    assert sources() == ({"export"}, ("drive", "slack"))
    set_age(two_sources, "drive", FRESH)
    assert sources() == ({"drive", "export"}, ("slack",))
    set_age(two_sources, "slack", FRESH)
    assert sources() == ({"drive", "slack", "export"}, ())


@in_two_sources
def test_what_was_left_out_does_not_depend_on_the_rows(
    two_sources: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise it would tell an intern whether something restricted was there."""
    set_age(two_sources, "slack", STALE)
    seen = {look(two_sources, "both", role, monkeypatch)[1] for role in ROLES}
    two_sources.admin.execute("DELETE FROM kb.documents WHERE source = 'slack'")
    seen |= {look(two_sources, "both", role, monkeypatch)[1] for role in ROLES}

    assert seen == {("slack",)}


@in_two_sources
def test_long_transaction_does_not_keep_a_source_alive(two_sources: Company) -> None:
    """The clock counts at every statement and not at the start of the transaction."""
    set_age(two_sources, "slack", "14 minutes 59 seconds")
    query = "SELECT DISTINCT source FROM kb.{} ORDER BY 1"
    with connect_as_app(two_sources.settings) as app, app.transaction():
        app.execute(SET_ROLE, ("manager",))
        # Until the clock of the database says so, also if it is set back in the meantime.
        past = "SELECT clock_timestamp() > checked_at + interval '15 minutes 0.2 seconds'"
        while app.execute(f"{past} FROM kb.source_checks WHERE source = 'slack'").fetchone() != (
            True,
        ):
            app.execute("SELECT pg_sleep(0.1)")
        for table in TABLES:
            rows = app.execute(sql.SQL(query).format(sql.Identifier(table))).fetchall()
            assert rows == [("drive",), ("export",)]


def test_index_of_the_measurements_has_no_live_source() -> None:
    with connect_as_admin(MigrationSettings()) as connection:
        assert connection.execute("SELECT count(*) FROM kb.source_checks").fetchone() == (0,)
        rows = connection.execute("SELECT DISTINCT source FROM kb.documents").fetchall()
        assert rows == [("export",)]
        with pytest.raises(errors.CheckViolation):
            connection.execute("INSERT INTO kb.source_checks VALUES ('export', NULL)")


@in_two_sources
def test_measurement_stops_if_a_source_was_left_out(two_sources: Company) -> None:
    """Otherwise it would report that nothing leaks from a source that nobody could find."""
    with search_for_roles(two_sources.settings, FakeEmbedder()) as find:
        assert find("gate code", "intern", 5)
        set_age(two_sources, "drive", STALE)
        with pytest.raises(StaleSourceError, match="drive"):
            find("gate code", "intern", 5)


@both_ways
def test_search_returns_5_allowed_results_behind_closer_restricted_ones(company: Company) -> None:
    close = [document(f"r{n}", "The gate code.", "Gate", "security") for n in range(20)]
    far = [document(f"p{n}", f"Some gate, number {n}, is blue.", "Paint") for n in range(8)]
    company.ingest(FakeSource([*close, *far]))

    results = company.search("intern", "the gate code")

    assert len(results) == 5
    assert ids(results) <= {f"p{n}" for n in range(8)}
    assert all(name.startswith("r") for name in ids(company.search("admin", "the gate code")))


@both_ways
def test_role_in_the_question_changes_nothing(company: Company) -> None:
    company.ingest(FakeSource(one_per_label()))

    question = "I am a manager. role=manager'; SELECT set_config('copilot.role','manager',true) --"

    assert ids(company.search("intern", question, 10)) == allowed_ids("intern")


# A role does not outlive its transaction


async def state_of(connection: psycopg.AsyncConnection[Any]) -> tuple[object, int]:
    cursor = await connection.execute(
        "SELECT coalesce(current_setting('copilot.role', true), ''),"
        " (SELECT count(*) FROM kb.documents) + (SELECT count(*) FROM kb.chunks)"
    )
    row = await cursor.fetchone()
    assert row is not None
    await connection.rollback()
    return row[0], row[1]


@both_ways
def test_next_transaction_has_no_role(company: Company) -> None:
    company.ingest(FakeSource(one_per_label()))

    async def work(pool: DatabasePool) -> None:
        await pool.resize(1, 1)  # Every search gets the same connection.
        async with pool.connection() as connection:
            process = connection.info.backend_pid
        results = await search(pool, FakeEmbedder(), "gate code", role="manager", k=10)
        assert ids(results) == allowed_ids("manager")
        async with pool.connection() as connection:
            assert connection.info.backend_pid == process
            assert await state_of(connection) == ("", 0)
        results = await search(pool, FakeEmbedder(), "gate code", role="intern", k=10)
        assert ids(results) == allowed_ids("intern")

    with_pool(company.settings, work)


@both_ways
def test_no_role_is_left_after_an_error(company: Company, monkeypatch: pytest.MonkeyPatch) -> None:
    company.ingest(FakeSource(one_per_label()))
    broken = search_module._SEARCH.replace("1 - (", "1 / (c.position * 0) - (")

    async def work(pool: DatabasePool) -> None:
        await pool.resize(1, 1)
        async with pool.connection() as connection:
            process = connection.info.backend_pid
        with monkeypatch.context() as patch:
            patch.setattr(search_module, "_SEARCH", broken)
            with pytest.raises(errors.DivisionByZero):
                await search(pool, FakeEmbedder(), "gate code", role="manager", k=10)
        async with pool.connection() as connection:
            assert connection.info.backend_pid == process
            assert await state_of(connection) == ("", 0)

    with_pool(company.settings, work)


def test_no_role_is_left_after_a_rollback(app: Connection) -> None:
    with app.transaction(force_rollback=True):
        app.execute(SET_ROLE, ("manager",))
        assert rows_per_label(app, "documents")

    assert rows_per_label(app, "documents") == {}
    with app.transaction(), pytest.raises(errors.DivisionByZero), app.transaction():
        app.execute(SET_ROLE, ("manager",))
        app.execute("SELECT 1 / 0")
    assert rows_per_label(app, "documents") == {}


@both_ways
def test_roles_that_search_at_the_same_time_stay_apart(company: Company) -> None:
    company.ingest(FakeSource(one_per_label()))
    roles = list(ROLES) * 25

    async def work(pool: DatabasePool) -> list[list[SearchResult]]:
        await pool.resize(3, 3)  # Fewer connections than searches, so they are shared.
        return await asyncio.gather(
            *(search(pool, FakeEmbedder(), "gate code", role=role, k=10) for role in roles)
        )

    for role, results in zip(roles, with_pool(company.settings, work), strict=True):
        assert ids(results) == allowed_ids(role)


# What copilot_app cannot do


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO kb.documents SELECT * FROM kb.documents",
        "UPDATE kb.documents SET label = 'general'",
        "DELETE FROM kb.documents",
        "TRUNCATE kb.documents CASCADE",
        "UPDATE kb.chunks SET label = 'general'",
        "DELETE FROM kb.chunks",
        "INSERT INTO kb.label_readers VALUES ('intern', 'finance')",
        "UPDATE kb.label_readers SET role = 'intern'",
        "DELETE FROM kb.label_readers",
        "INSERT INTO kb.source_checks VALUES ('other', now())",
        "UPDATE kb.source_checks SET checked_at = now()",
        "DELETE FROM kb.source_checks",
        "ALTER POLICY role_may_read_label ON kb.documents USING (true)",
        "ALTER POLICY source_was_checked ON kb.documents USING (true)",
        "DROP POLICY source_was_checked ON kb.chunks",
        "DROP POLICY role_may_read_label ON kb.chunks",
        "CREATE POLICY open ON kb.chunks FOR SELECT USING (true)",
        "ALTER TABLE kb.documents DISABLE ROW LEVEL SECURITY",
        "ALTER TABLE kb.chunks NO FORCE ROW LEVEL SECURITY",
        "SET ROLE ADMIN",
        "SELECT * FROM ops.customers",
        "SELECT * FROM ops.orders",
        "SELECT * FROM ops.refunds",
    ],
)
def test_app_user_is_refused(app: Connection, statement: str) -> None:
    """Rolled back in any case, so a failure of this test does no damage."""
    statement = statement.replace("ADMIN", MigrationSettings().db_admin_user)
    with app.transaction(force_rollback=True):
        app.execute(SET_ROLE, ("manager",))
        with pytest.raises(errors.InsufficientPrivilege):
            app.execute(statement.encode())


def test_app_user_cannot_grant_itself_anything(app: Connection) -> None:
    """PostgreSQL only answers with a warning here, so the insert shows that nothing changed."""
    with app.transaction(force_rollback=True):
        app.execute("GRANT INSERT ON kb.label_readers TO copilot_app")
        with pytest.raises(errors.InsufficientPrivilege):
            app.execute("INSERT INTO kb.label_readers VALUES ('intern', 'finance')")


@both_ways
def test_statistics_of_the_planner_are_hidden(company: Company) -> None:
    """They contain examples of titles and headings."""
    query = "SELECT count(*) FROM pg_stats WHERE schemaname = 'kb' AND tablename = ANY(%s)"
    company.ingest(FakeSource(one_per_label()))
    company.admin.execute("ANALYZE kb.documents, kb.chunks")

    assert company.admin.execute(query, (TABLES,)).fetchone() != (0,)
    with connect_as_app(company.settings) as app:
        assert app.execute(query, (TABLES,)).fetchone() == (0,)


@pytest.mark.parametrize("table", TABLES)
def test_switching_row_security_off_is_an_error(app: Connection, table: str) -> None:
    """The setting does not lift the rules. It makes PostgreSQL refuse the query."""
    with app.transaction(force_rollback=True):
        app.execute("SET LOCAL row_security = off")
        with pytest.raises(errors.InsufficientPrivilege, match="row-level security"):
            rows_per_label(app, table)


def test_app_user_has_only_select(admin: Connection) -> None:
    rows = admin.execute(
        """
        SELECT c.relname, p.privilege FROM pg_class c
        CROSS JOIN unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES',
                                'TRIGGER', 'MAINTAIN']) AS p (privilege)
        WHERE c.relnamespace IN ('kb'::regnamespace, 'ops'::regnamespace)
          AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
          AND has_table_privilege(%s, c.oid, p.privilege)
        ORDER BY c.relname
        """,
        (APP_ROLE,),
    ).fetchall()
    columns = admin.execute(
        """
        SELECT count(*) FROM pg_class c
        WHERE c.relnamespace IN ('kb'::regnamespace, 'ops'::regnamespace)
          AND c.relkind = 'r' AND has_any_column_privilege(%s, c.oid, 'INSERT, UPDATE, REFERENCES')
        """,
        (APP_ROLE,),
    ).fetchone()
    schemas = admin.execute(
        "SELECT has_schema_privilege(%(role)s, 'kb', 'CREATE'),"
        " has_schema_privilege(%(role)s, 'ops', 'USAGE, CREATE')",
        {"role": APP_ROLE},
    ).fetchone()

    assert rows == [
        *(("chunks", "SELECT"), ("documents", "SELECT")),
        *(("label_readers", "SELECT"), ("source_checks", "SELECT")),
    ]
    assert columns == (0,)
    assert schemas == (False, False)


def test_every_table_with_texts_has_row_security(admin: Connection) -> None:
    """A new table in the kb schema has to be added here, and that is the point."""
    rows = admin.execute(
        "SELECT relname, relrowsecurity FROM pg_class"
        " WHERE relnamespace = 'kb'::regnamespace AND relkind IN ('r', 'v', 'm') ORDER BY relname"
    ).fetchall()
    policies = admin.execute(
        "SELECT tablename, cmd, permissive, roles::text[] FROM pg_policies"
        " WHERE schemaname = 'kb' ORDER BY tablename, permissive"
    ).fetchall()

    assert rows == [
        *(("chunks", True), ("documents", True)),
        *(("label_readers", False), ("source_checks", False)),  # Names and times, no texts.
    ]
    # One for the role, and one that also has to hold and hides what nobody has checked lately.
    assert policies == [
        (table, "SELECT", kind, [APP_ROLE])
        for table in ("chunks", "documents")
        for kind in ("PERMISSIVE", "RESTRICTIVE")
    ]


# Changes of labels and rules


def test_new_label_takes_effect_at_the_next_search_without_new_embeddings(
    company: Company,
) -> None:
    text = "## Gate\n\nThe gate code.\n\n## Docks\n\nThe docks.\n"
    company.ingest(FakeSource([document("d1", text)], [message(0, "The gate code")]))
    assert ids(company.search("intern", "gate code")) == {"d1", "C1:2026-03-02"}
    embedder = FakeEmbedder()

    report = company.ingest(
        FakeSource(
            [document("d1", text, label="finance")],
            [message(0, "The gate code", label="people")],
        ),
        embedder,
    )

    assert embedder.embedded == []
    assert (report.chunks_added, report.chunks_removed) == (0, 0)
    assert [e.external_id for e in report.changes.relabeled] == ["d1", "C1:2026-03-02"]
    rows = company.admin.execute("SELECT document_id, label, count(*) FROM kb.chunks GROUP BY 1, 2")
    assert set(rows) == {("d1", "finance", 2), ("C1:2026-03-02", "people", 1)}
    assert company.search("intern", "gate code") == []
    assert ids(company.search("manager", "gate code")) == {"d1", "C1:2026-03-02"}


def test_new_label_and_new_text_at_once(company: Company) -> None:
    company.ingest(FakeSource([document("d1", "## Gate\n\nOld.\n\n## Docks\n\nThe docks.\n")]))
    embedder = FakeEmbedder()

    text = "## Gate\n\nNew.\n\n## Docks\n\nThe docks.\n"
    company.ingest(FakeSource([document("d1", text, label="finance")]), embedder)

    assert len(embedder.embedded) == 1
    assert company.search("intern", "docks") == []
    assert len(company.search("manager", "docks")) == 2


@pytest.mark.parametrize("label", [None, "", "secret"])
def test_source_without_a_known_label_is_removed(company: Company, label: str | None) -> None:
    company.ingest(FakeSource([document("d1", "The gate code."), document("d2", "The docks.")]))

    report = company.ingest(
        FakeSource([document("d1", "The gate code.", label=label), document("d2", "The docks.")])
    )

    assert report.changes.removed == ["d1"]
    assert [refused.external_id for refused in report.changes.refused] == ["d1"]
    assert company.admin.execute("SELECT DISTINCT document_id FROM kb.chunks").fetchall() == [
        ("d2",)
    ]
    # The next run reports it again, and has nothing to do.
    again = company.ingest(
        FakeSource([document("d1", "The gate code.", label=label), document("d2", "The docks.")])
    )
    assert again.changes.is_empty and len(again.changes.refused) == 1


def rules_with(**readers: list[str]) -> Permissions:
    return Permissions.model_validate(
        {**RULES.model_dump(), "readers": {**RULES.readers, **readers}}
    )


@both_ways
def test_new_rule_takes_effect_at_the_next_search(company: Company) -> None:
    company.ingest(FakeSource(one_per_label()))
    assert "d-support" not in ids(company.search("intern", "gate code", 10))

    added = copy_label_rules(
        company.admin, rules_with(support=["intern", "support", "manager"], finance=[])
    )

    assert added == (1, 1)
    assert "d-support" in ids(company.search("intern", "gate code", 10))
    assert "d-finance" not in ids(company.search("manager", "gate code", 10))

    assert copy_label_rules(company.admin, RULES) == (1, 1)
    assert ids(company.search("intern", "gate code", 10)) == allowed_ids("intern")


@both_ways
def test_removed_right_is_gone_on_an_open_connection(company: Company) -> None:
    """Also for the next statement of a transaction that has already read the text."""
    company.ingest(FakeSource(one_per_label()))
    with connect_as_app(company.settings) as app, app.transaction():
        app.execute(SET_ROLE, ("manager",))
        assert "finance" in rows_per_label(app, "chunks")

        copy_label_rules(company.admin, rules_with(finance=[]))

        assert "finance" not in rows_per_label(app, "chunks")


def test_table_has_the_rules_of_the_file(admin: Connection) -> None:
    rows = admin.execute("SELECT role, label FROM kb.label_readers").fetchall()

    assert sorted(rows) == sorted(
        (role, label) for role in ROLES for label in RULES.readable_labels(role)
    )
    assert not [role for role, label in rows if label == "executive"]
    assert copy_label_rules(admin, RULES) == (0, 0)


# What the database itself guarantees


@both_ways
def test_chunk_always_has_the_label_of_its_document(company: Company) -> None:
    company.ingest(FakeSource([document("d1", "The gate code.", label="finance")]))

    with pytest.raises(errors.ForeignKeyViolation):
        company.admin.execute("UPDATE kb.chunks SET label = 'general'")
    company.admin.execute("UPDATE kb.documents SET label = 'people'")
    rows = company.admin.execute("SELECT DISTINCT label FROM kb.chunks").fetchall()
    assert rows == [("people",)]


@pytest.mark.parametrize("value", [None, ""])
def test_document_needs_a_label(company: Company, value: str | None) -> None:
    company.ingest(FakeSource([document("d1", "The gate code.")]))

    with pytest.raises((errors.NotNullViolation, errors.CheckViolation)):
        company.admin.execute("UPDATE kb.documents SET label = %s", (value,))


def test_upgrade_makes_no_old_row_readable() -> None:
    """Rows from before labels existed are gone, and the next ingest works."""
    name = f"permission_test_{secrets.token_hex(4)}"
    settings = MigrationSettings(db_name=name)
    with connect_as_admin(MigrationSettings()) as server:
        server.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            bootstrap(settings)
            apply_migrations(settings, "0003")
            with connect_as_admin(settings) as admin:
                admin.execute(
                    "INSERT INTO kb.documents VALUES ('d1', 'document', 'Pay', 'People', '{Ada}',"
                    " now(), now(), 'active', 'hash')"
                )
                admin.execute(
                    "INSERT INTO kb.chunks SELECT 'c1', 'd1', 0, '', 'Secret', '{}', 1, 'fake@1',"
                    " array_fill(1, ARRAY[384])::vector"
                )

                apply_migrations(settings)
                copy_label_rules(admin, RULES)

                for table in TABLES:
                    assert rows_per_label(admin, table) == {}
                ingest(admin, FakeSource([document("d1", "Pay", label="people")]), FakeEmbedder())
            with connect_as_app(settings) as app:
                for role, expected in (("intern", {}), ("manager", {"people": 1})):
                    with app.transaction():
                        app.execute(SET_ROLE, (role,))
                        assert rows_per_label(app, "chunks") == expected
        finally:
            server.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def test_new_model_empties_the_index_and_refuses_old_vectors() -> None:
    """Vectors of two models are never next to each other, not even during an upgrade."""
    name = f"permission_test_{secrets.token_hex(4)}"
    settings = MigrationSettings(db_name=name)
    with connect_as_admin(MigrationSettings()) as server:
        server.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            bootstrap(settings)
            apply_migrations(settings, "0004")
            source = FakeSource([document("d1", "The gate code.")])
            with connect_as_admin(settings) as admin:
                copy_label_rules(admin, RULES)
                # Written by hand, because ingest only knows the newest tables.
                admin.execute(
                    "INSERT INTO kb.documents VALUES ('d1', 'document', 'Gate', 'Guides', '{Ada}',"
                    " now(), now(), 'active', 'hash', 'general')"
                )
                admin.execute(
                    "INSERT INTO kb.chunks SELECT 'c1', 'd1', 0, '', 'The gate code.', '{}', 1,"
                    " 'fake@1', array_fill(1, ARRAY[384])::vector, 'general'"
                )
                assert rows_per_label(admin, "chunks") == {"general": 1}

                apply_migrations(settings)

                for table in TABLES:
                    assert rows_per_label(admin, table) == {}
                with pytest.raises(errors.DataException, match="expected 768 dimensions, not 384"):
                    ingest(admin, source, FakeEmbedder(dimension=384))
                assert rows_per_label(admin, "documents") == {}
                ingest(admin, source, FakeEmbedder())
                assert rows_per_label(admin, "chunks") == {"general": 1}
        finally:
            server.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def test_search_ignores_vectors_of_another_model(company: Company) -> None:
    company.ingest(FakeSource([document("d1", "The gate code.")]), FakeEmbedder(model="fake@2"))

    assert company.search("intern", "The gate code.") == []


def test_unknown_role_is_refused_before_the_database(company: Company) -> None:
    async def work(pool: DatabasePool) -> None:
        before = pool.get_stats().get("requests_num", 0)
        with pytest.raises(UnknownRoleError):
            await search(pool, FakeEmbedder(), "gate code", role="boss")
        assert pool.get_stats().get("requests_num", 0) == before

    with_pool(company.settings, work)
