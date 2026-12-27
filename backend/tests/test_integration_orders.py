"""Integration tests for the ops tables. Start the local stack with "make up" first."""

from collections.abc import Iterator

import psycopg
import pytest
from psycopg import Connection, errors, sql

from copilot.config import APP_ROLE, MigrationSettings, Settings
from larkfield.company import load_company_data
from larkfield.order_figures import order_figures
from larkfield.orders import generate
from larkfield.seed import load

pytestmark = pytest.mark.integration

TABLES = ["customers", "orders", "refunds"]


@pytest.fixture
def app_connection() -> Iterator[Connection]:
    settings = Settings()
    with _connect(settings, APP_ROLE, settings.db_app_password.get_secret_value()) as connection:
        yield connection


@pytest.fixture
def admin_connection() -> Iterator[Connection]:
    settings = MigrationSettings()
    password = settings.db_admin_password.get_secret_value()
    with _connect(settings, settings.db_admin_user, password) as connection:
        yield connection


def _connect(settings: Settings, user: str, password: str) -> Connection:
    return psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=user,
        password=password,
        connect_timeout=5,
        autocommit=True,
    )


@pytest.mark.parametrize("table", TABLES)
def test_app_user_cannot_read(app_connection: Connection, table: str) -> None:
    with pytest.raises(errors.InsufficientPrivilege):
        app_connection.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier("ops", table)))


@pytest.mark.parametrize("table", TABLES)
def test_app_user_has_no_privilege_at_all(admin_connection: Connection, table: str) -> None:
    """The schema blocks every statement above, so look at the table's own grants too."""
    row = admin_connection.execute(
        """
        SELECT has_schema_privilege(%(role)s, 'ops', 'USAGE, CREATE'),
               has_table_privilege(%(role)s, %(table)s,
                   'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER'),
               has_any_column_privilege(%(role)s, %(table)s, 'SELECT, INSERT, UPDATE, REFERENCES')
        """,
        {"role": APP_ROLE, "table": f"ops.{table}"},
    ).fetchone()

    assert row == (False, False, False)


def test_database_holds_exactly_the_generated_rows(admin_connection: Connection) -> None:
    rows = generate(load_company_data())
    before = _checksums(admin_connection)

    load(admin_connection, rows)

    assert _checksums(admin_connection) == before
    for table, expected in (
        ("customers", rows.customers),
        ("orders", rows.orders),
        ("refunds", rows.refunds),
    ):
        count = admin_connection.execute(
            sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("ops", table))
        ).fetchone()
        assert count == (len(expected),)


def test_failed_load_keeps_the_old_rows(admin_connection: Connection) -> None:
    rows = generate(load_company_data())
    before = _checksums(admin_connection)
    broken = type(rows)(rows.customers, rows.orders, rows.refunds + rows.refunds[:1])

    with pytest.raises(errors.UniqueViolation):
        load(admin_connection, broken)

    assert _checksums(admin_connection) == before


def test_approved_refunds_never_exceed_the_price(admin_connection: Connection) -> None:
    row = admin_connection.execute(
        """
        SELECT count(*) FROM ops.orders o
        WHERE o.price_cents < (SELECT sum(r.amount_cents) FROM ops.refunds r
                               WHERE r.order_id = o.id AND r.status = 'approved')
        """
    ).fetchone()

    assert row == (0,)


def _checksums(connection: Connection) -> list[object]:
    connection.execute("SET TIME ZONE 'UTC'")
    return [
        connection.execute(
            sql.SQL("SELECT md5(string_agg(t::text, '|' ORDER BY id)) FROM {} t").format(
                sql.Identifier("ops", table)
            )
        ).fetchone()
        for table in TABLES
    ]


def test_figures_in_finance_documents_match_the_database(admin_connection: Connection) -> None:
    """The documents quote figures from the generator. SQL has to arrive at the same ones."""
    figures = order_figures(generate(load_company_data()))
    rows = admin_connection.execute(
        """
        SELECT to_char(ordered_at AT TIME ZONE 'UTC', 'YYYY-MM') AS month,
               count(*),
               round(sum(price_cents) FILTER (WHERE status <> 'cancelled') / 100.0),
               count(*) FILTER (WHERE delivered_at > promised_at)
        FROM ops.orders GROUP BY month
        """
    ).fetchall()
    assert len(rows) == 18
    for month, orders, billed, late in rows:
        assert figures[f"{month}.orders"] == f"{orders:,}"
        assert figures[f"{month}.billed"] == f"${billed:,}"
        assert figures[f"{month}.late"] == f"{late:,}"
