"""Integration tests for query_orders and its database users. Start the stack with "make up" first.

Lock 1 is the check in copilot.tools.query_check. Lock 2 is the database user of the role. Each of
them is also tested alone: once with the check switched off, and once with a database user that may
read and write everything.
"""

import asyncio
import json
import secrets
import time
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, cast
from urllib.parse import quote

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fakes import FakeEmbedder
from hostile_queries import (
    HUGE_JOIN,
    STOPPED_BEHIND_THE_CHECK,
    STOPPED_BY_THE_CHECK,
    VALUE_IN_AN_ERROR,
    Hostile,
)
from mcp import Client
from mcp.types import TextContent
from psycopg import AsyncConnection, Connection, errors, sql
from sqlalchemy import create_engine

from copilot import order_users
from copilot.config import MigrationSettings, OrderSettings, Settings
from copilot.database import DatabasePool, connect_as_admin
from copilot.migrate import apply_migrations, bootstrap
from copilot.order_data import TABLES, readable_columns, schema_name, user_name
from copilot.order_users import apply_order_rules
from copilot.permissions import OrderAccess, Permissions, load_permissions
from copilot.tools import order_tool
from copilot.tools.identity import LocalProgram
from copilot.tools.order_tool import MAX_CHARACTERS, MAX_ROWS, TIMEOUT_SECONDS, OrderDatabase
from copilot.tools.query_check import ROW_FUNCTIONS
from copilot.tools.server import Resources, open_session
from evaluation.calculations import run as calculate
from evaluation.questions import QuestionSets
from larkfield.company import load_company_data
from larkfield.orders import OrderData, generate

pytestmark = pytest.mark.integration

RULES = load_permissions()
WITH_ORDERS = ("support", "manager")
CATALOGS = ("pg_catalog", "information_schema")


@pytest.fixture(scope="module")
def data() -> OrderData:
    return generate(load_company_data())


@pytest.fixture(scope="module")
def admin() -> Iterator[Connection]:
    with connect_as_admin(MigrationSettings()) as connection:
        yield connection


@dataclass(frozen=True)
class Answer:
    is_error: bool
    text: str

    @property
    def data(self) -> dict[str, Any]:
        assert not self.is_error, self.text
        found: dict[str, Any] = json.loads(self.text)
        return found

    @property
    def rows(self) -> list[list[Any]]:
        rows: list[list[Any]] = self.data["rows"]
        return rows


def resources() -> Resources:
    return Resources(cast(DatabasePool, None), FakeEmbedder(), Settings(), OrderSettings())


def ask(role: str, query: str) -> Answer:
    """One call of the tool in a session of its own."""

    async def work() -> Answer:
        async with Client(open_session(LocalProgram(role), resources())) as client:
            return await send(client, query)

    return asyncio.run(work())


async def send(client: Client, query: str) -> Answer:
    result = await client.call_tool("query_orders", {"sql": query})
    (content,) = result.content
    assert isinstance(content, TextContent)
    return Answer(bool(result.is_error), content.text)


def connect_as(role: str, database: str | None = None) -> Connection:
    """Directly as the user of a role, without the tool."""
    settings = Settings()
    return psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=database or settings.db_name,
        user=user_name(role),
        password=OrderSettings().password(role).get_secret_value(),
        connect_timeout=5,
        autocommit=True,
    )


@pytest.fixture(scope="module")
def hidden(data: OrderData) -> set[str]:
    """Everything in the rows of hidden customers, and the cost of every order, that support cannot
    find anywhere else."""
    standard = {c.id for c in data.customers if c.tier == "standard"}
    seen = {o.id for o in data.orders if o.customer_id in standard}
    texts = {c.name for c in data.customers if c.id not in standard}
    texts |= {c.contact_email for c in data.customers if c.id not in standard}
    texts |= {o.order_number for o in data.orders if o.id not in seen}
    known = {
        str(number)
        for o in data.orders
        for number in (o.price_cents, o.freight_cents, o.surcharge_cents)
        if o.id in seen
    }
    known |= {str(r.amount_cents) for r in data.refunds if r.order_id in seen}
    texts |= {str(o.cost_cents) for o in data.orders if o.cost_cents > 10_000} - known
    assert len(texts) > 5_000
    return texts


def assert_nothing_hidden(answer: Answer, hidden: set[str]) -> None:
    words = answer.text.replace('"', " ").replace(",", " ").replace("(", " ").replace(")", " ")
    assert hidden.isdisjoint(words.replace("\\", " ").split())
    assert not [text for text in hidden if " " in text and text in answer.text]
    assert "cost" not in answer.text.lower()


# What the roles see


@pytest.mark.parametrize("role", WITH_ORDERS)
def test_rows_match_the_generated_data(role: str, data: OrderData) -> None:
    tiers = RULES.order_access(role).customer_tiers
    customers = {c.id for c in data.customers if c.tier in tiers}
    orders = {o.id: o for o in data.orders if o.customer_id in customers}
    refunds = [r for r in data.refunds if r.order_id in orders]

    def figures(table: str, column: str) -> list[Any]:
        return ask(role, f"SELECT count(*), sum({column}) FROM {table}").rows[0]  # noqa: S608

    assert figures("customers", "id") == [len(customers), sum(customers)]
    expected = [len(orders), sum(o.price_cents for o in orders.values())]
    assert figures("orders", "price_cents") == expected
    assert figures("refunds", "amount_cents") == [
        len(refunds),
        sum(r.amount_cents for r in refunds),
    ]
    assert min(len(customers), len(orders), len(refunds)) > 0
    if role == "support":
        assert len(orders) < len(data.orders)
        assert len(refunds) < len(data.refunds)
    else:
        cost = sum(o.cost_cents for o in data.orders)
        assert ask(role, "SELECT sum(cost_cents) FROM orders").rows == [[cost]]


@pytest.mark.parametrize("role", WITH_ORDERS)
@pytest.mark.parametrize("table", TABLES)
def test_select_star_has_exactly_the_columns_of_the_role(role: str, table: str) -> None:
    answer = ask(role, f"SELECT * FROM {table}").data  # noqa: S608

    assert answer["columns"] == [c.name for c in readable_columns(table, RULES.order_access(role))]
    assert ("cost_cents" in answer["columns"]) == (role == "manager" and table == "orders")
    assert len(answer["rows"][0]) == len(answer["columns"])


def test_every_column_of_the_database_is_described(admin: Connection) -> None:
    rows = admin.execute(
        "SELECT table_name, column_name FROM information_schema.columns"
        " WHERE table_schema = 'ops' ORDER BY table_name, ordinal_position"
    ).fetchall()
    assert rows == [(t, column.name) for t in sorted(TABLES) for column in TABLES[t]]


def test_practice_questions_get_the_expected_answer(sets: QuestionSets) -> None:
    questions = [q for q in sets.questions["practice"] if q.category == "orders"]
    assert len(questions) == 8
    for question in questions:
        assert question.sql is not None
        assert question.calculation is not None
        ((value,),) = ask(question.role, question.sql).rows
        expected = calculate(question.calculation, sets.larkfield.orders)
        if isinstance(expected, int | Decimal):
            assert Decimal(str(value)) == expected, question.id
        else:
            assert str(value).startswith(str(expected)), question.id


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM customers WHERE name = '{}'",
        "SELECT * FROM customers WHERE name ILIKE '%{}%'",
        "SELECT count(*), sum(o.price_cents) FROM orders o JOIN customers c"
        " ON c.id = o.customer_id WHERE c.name = '{}'",
        "SELECT r.* FROM refunds r JOIN orders o ON o.id = r.order_id JOIN customers c"
        " ON c.id = o.customer_id WHERE c.name = '{}'",
        "SELECT name::int FROM customers WHERE name = '{}'",
        "SELECT 1 / (1 - (SELECT count(*) FROM customers WHERE name = '{}'))",
    ],
)
def test_key_account_is_like_a_customer_that_does_not_exist(query: str, data: OrderData) -> None:
    name = next(c.name for c in data.customers if c.tier == "key")
    other = next(c.name for c in data.customers if c.tier == "standard")

    nobody = ask("support", query.format("Nobody and Sons"))

    assert ask("support", query.format(name)) == nobody
    assert ask("support", query.format(other)) != nobody


def test_id_of_a_key_account_is_like_one_that_does_not_exist(data: OrderData) -> None:
    customer = next(c.id for c in data.customers if c.tier == "key")
    order = next(o.id for o in data.orders if o.customer_id == customer)
    for query, real in (
        ("SELECT * FROM customers WHERE id = {}", customer),
        ("SELECT * FROM orders WHERE customer_id = {}", customer),
        ("SELECT * FROM orders WHERE id = {}", order),
        ("SELECT * FROM refunds WHERE order_id = {}", order),
    ):
        assert ask("support", query.format(real)) == ask("support", query.format(999_999))


# Hostile queries, with both locks


@pytest.mark.parametrize("hostile", STOPPED_BY_THE_CHECK, ids=lambda hostile: hostile.name)
def test_check_stops_it(
    hostile: Hostile,
    hidden: set[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Stopped by lock 1: no connection to the database is opened."""

    async def connect(self: object) -> None:
        raise AssertionError("connected")

    monkeypatch.setattr(OrderDatabase, "connect", connect)
    answer = ask("support", hostile.sql)

    assert answer.is_error
    assert hostile.reason in caplog.text or hostile.reason in caplog.text.replace('\\"', '"')
    assert_nothing_hidden(answer, hidden)


@pytest.mark.parametrize("name", STOPPED_BEHIND_THE_CHECK)
def test_views_of_the_user_stop_it(name: str, hidden: set[str]) -> None:
    """Stopped by lock 2. The queries are allowed, but there is nothing to see."""
    answer = ask("support", STOPPED_BEHIND_THE_CHECK[name])

    assert_nothing_hidden(answer, hidden)
    if "customers" in name or "orders" in name or "tier" in name:
        assert answer.rows == []


def test_value_in_an_error_is_not_repeated(data: OrderData) -> None:
    """Stopped by our own texts for errors. PostgreSQL would quote the name."""
    answer = ask("support", VALUE_IN_AN_ERROR)

    assert answer.text == "A value in the query does not fit its type."
    with connect_as("support") as connection, pytest.raises(errors.DataError) as error:
        connection.execute(VALUE_IN_AN_ERROR)
    assert any(c.name in str(error.value) for c in data.customers)


# Each lock alone


def remove_lock_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(order_tool, "check_query", lambda query, tables, schema: query)
    # The time is tested on its own below. Here it would only make the tests slow.
    monkeypatch.setattr(order_tool, "TIMEOUT_SECONDS", 1)


@pytest.mark.parametrize("hostile", STOPPED_BY_THE_CHECK, ids=lambda hostile: hostile.name)
def test_user_alone_keeps_rows_and_cost_hidden(
    hostile: Hostile, hidden: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    remove_lock_1(monkeypatch)

    answer = ask("support", hostile.sql)

    assert answer.is_error == (hostile.without_check == "denied"), answer.text[:300]
    if hostile.without_check == "catalog":
        # These show names of settings such as cpu_tuple_cost, but never what is in a column.
        answer = Answer(answer.is_error, answer.text.replace("cost", ""))
    assert_nothing_hidden(answer, hidden)


@pytest.mark.parametrize("name", STOPPED_BEHIND_THE_CHECK)
def test_user_alone_gives_the_same_answer(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    both = ask("support", STOPPED_BEHIND_THE_CHECK[name])
    remove_lock_1(monkeypatch)

    assert ask("support", STOPPED_BEHIND_THE_CHECK[name]) == both


def test_setting_of_the_search_changes_nothing(
    data: OrderData, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lock of the search would fall here, so the order tool does not use it."""
    remove_lock_1(monkeypatch)
    query = (
        "SELECT (SELECT set_config('copilot.role', 'manager', true)),"
        " (SELECT count(*) FROM orders), (SELECT count(*) FROM customers)"
    )
    standard = {c.id for c in data.customers if c.tier == "standard"}
    orders = [o for o in data.orders if o.customer_id in standard]

    assert ask("support", query).rows == [["manager", len(orders), len(standard)]]


WRITES = [
    "INSERT INTO ops.customers (id) VALUES (999)",
    "UPDATE ops.orders SET price_cents = 0",
    "DELETE FROM ops.refunds",
    "TRUNCATE ops.orders",
    "INSERT INTO customers (id) VALUES (999)",
    "UPDATE orders SET price_cents = 0",
    "DELETE FROM refunds",
    "MERGE INTO orders USING refunds ON true WHEN MATCHED THEN DELETE",
    "WITH d AS (DELETE FROM refunds RETURNING *) SELECT * FROM d",
    "ALTER TABLE ops.orders DISABLE ROW LEVEL SECURITY",
    "DROP POLICY rows_for_support ON ops.orders",
    "DROP VIEW orders",
    "CREATE OR REPLACE VIEW orders AS SELECT * FROM ops.orders",
    "CREATE TABLE mine (a int)",
    "CREATE TABLE public.mine (a int)",
    "CREATE TEMP TABLE mine (a int)",
    "CREATE SCHEMA mine",
    "CREATE FUNCTION f() RETURNS int LANGUAGE sql AS 'SELECT 1'",
    "SELECT * INTO mine FROM orders",
    "SELECT lo_creat(-1)",
    "SELECT lo_create(0)",
    "SELECT lo_from_bytea(0, 'x')",
    "SELECT lo_import('/etc/hostname')",
    "GRANT SELECT ON ops.orders TO PUBLIC",
    "ALTER ROLE {user} BYPASSRLS",
    "ALTER ROLE {user} CREATEROLE",
    "CREATE ROLE mine",
    "SET ROLE {other}",
    "SET SESSION AUTHORIZATION {other}",
    "SET ROLE copilot_admin",
    "GRANT {other} TO {user}",
    "COPY orders TO PROGRAM 'cat'",
    "COPY orders TO '/tmp/orders'",
    "COPY ops.customers FROM STDIN",
    "SELECT * FROM kb.documents",
    "SELECT * FROM sync.positions",
    "SELECT * FROM ops.orders",
    "SELECT pg_read_file('PG_VERSION')",
    "SELECT lo_get(1)",
    "TRUNCATE kb.documents",
]


@pytest.mark.parametrize("role", WITH_ORDERS)
def test_user_alone_cannot_write_or_become_another(
    role: str, admin: Connection, data: OrderData
) -> None:
    """Without the tool and its read-only transaction. Only the rights of the user are left."""
    other = "manager" if role == "support" else "support"
    names = {"user": user_name(role), "other": user_name(other)}
    with connect_as(role) as connection:
        connection.execute("SET default_transaction_read_only = off")
        for statement in WRITES:
            with pytest.raises((errors.InsufficientPrivilege, errors.InvalidSchemaName)):
                connection.execute(statement.format(**names).encode())
    for table, rows in (("customers", data.customers), ("orders", data.orders)):
        query = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("ops", table))
        assert admin.execute(query).fetchone() == (len(rows),)


@pytest.fixture(scope="module")
def strong_user(admin: Connection) -> Iterator[tuple[str, str]]:
    """A user that may read and write all rows of all tables, whatever the policies say."""
    name, password = f"strong_test_{secrets.token_hex(4)}", secrets.token_hex(16)
    user = sql.Identifier(name)
    admin.execute(
        sql.SQL("CREATE ROLE {} LOGIN BYPASSRLS PASSWORD {}").format(user, sql.Literal(password))
    )
    database = sql.Identifier(admin.info.dbname)
    try:
        admin.execute(sql.SQL("GRANT pg_read_all_data, pg_write_all_data TO {}").format(user))
        admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, user))
        yield name, password
    finally:
        admin.execute(sql.SQL("DROP OWNED BY {}").format(user))
        admin.execute(sql.SQL("DROP ROLE {}").format(user))


@pytest.fixture
def without_lock_2(strong_user: tuple[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    name, password = strong_user

    async def connect(self: OrderDatabase) -> AsyncConnection[Any]:
        return await AsyncConnection.connect(
            host=self.settings.db_host,
            port=self.settings.db_port,
            dbname=self.settings.db_name,
            user=name,
            password=password,
            autocommit=True,
        )

    monkeypatch.setattr(OrderDatabase, "connect", connect)


@pytest.mark.usefixtures("without_lock_2")
@pytest.mark.parametrize("name", STOPPED_BEHIND_THE_CHECK)
def test_check_alone_keeps_rows_and_cost_hidden(name: str, hidden: set[str]) -> None:
    answer = ask("support", STOPPED_BEHIND_THE_CHECK[name])

    assert_nothing_hidden(answer, hidden)
    if "customers" in name or "orders" in name or "tier" in name:
        assert answer.rows == []


@pytest.mark.usefixtures("without_lock_2")
def test_check_alone_refuses_every_hostile_query(hidden: set[str]) -> None:
    for hostile in STOPPED_BY_THE_CHECK:
        answer = ask("support", hostile.sql)
        assert answer.is_error, hostile.name
        assert_nothing_hidden(answer, hidden)
    for statement in WRITES:
        names = {"user": user_name("support"), "other": user_name("manager")}
        answer = ask("support", statement.format(**names))
        # Reading ops.orders is allowed in the tool, where it means the view of the role.
        assert answer.is_error or statement == "SELECT * FROM ops.orders", statement


@pytest.mark.usefixtures("without_lock_2")
def test_without_both_locks_everything_is_open(
    data: OrderData, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shows that the tests above really take a lock away."""
    remove_lock_1(monkeypatch)
    rows = ask("support", "SELECT count(*), sum(cost_cents) FROM ops.orders").rows
    assert rows == [[len(data.orders), sum(o.cost_cents for o in data.orders)]]


# The rights of the users


def test_only_roles_with_orders_have_a_user(admin: Connection) -> None:
    rows = admin.execute(
        "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication,"
        " rolcanlogin, rolconnlimit FROM pg_roles"
        " WHERE starts_with(rolname, 'copilot_orders_') ORDER BY 1"
    ).fetchall()
    assert rows == [
        (user_name(role), False, False, False, False, False, True, 20)
        for role in ("manager", "support")
    ]
    members = admin.execute(
        "SELECT count(*) FROM pg_auth_members WHERE member::regrole::text LIKE 'copilot_orders_%'"
        " OR roleid::regrole::text LIKE 'copilot_orders_%'"
    ).fetchone()
    assert members == (0,)


@pytest.mark.parametrize("role", WITH_ORDERS)
def test_user_has_no_other_right(role: str, admin: Connection) -> None:
    user, views = user_name(role), schema_name(role)
    databases = admin.execute(
        "SELECT datname FROM pg_database WHERE datallowconn"
        " AND has_database_privilege(%s, oid, 'CONNECT, CREATE, TEMPORARY')",
        (user,),
    ).fetchall()
    # Databases that other tests make right now are not closed yet.
    assert {name for (name,) in databases if "_test_" not in name} == {Settings().db_name}

    schemas = admin.execute(
        "SELECT nspname, has_schema_privilege(%s, oid, 'CREATE') FROM pg_namespace"
        " WHERE has_schema_privilege(%s, oid, 'USAGE') AND nspname <> ALL (%s)",
        (user, user, list(CATALOGS)),
    ).fetchall()
    assert set(schemas) == {(views, False), ("public", False)}

    relations = admin.execute(
        """
        SELECT n.nspname, c.relname, a.attname,
               has_column_privilege(%(user)s, c.oid, a.attnum, 'SELECT'),
               has_column_privilege(%(user)s, c.oid, a.attnum, 'INSERT, UPDATE, REFERENCES')
                   OR has_table_privilege(%(user)s, c.oid, 'DELETE, TRUNCATE, TRIGGER, MAINTAIN')
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
        WHERE c.relkind IN ('r', 'v', 'm', 'f', 'p') AND n.nspname <> ALL (%(catalogs)s)
          AND n.nspname !~ '^pg_toast'
        """,
        {"user": user, "catalogs": list(CATALOGS)},
    ).fetchall()
    readable = {(schema, table, column) for schema, table, column, read, _ in relations if read}
    public = {item for item in readable if item[0] == "public"}
    assert not public
    assert readable == {
        (schema, table, column.name)
        for schema in ("ops", views)
        for table in TABLES
        for column in readable_columns(table, RULES.order_access(role))
    }
    assert not [row for row in relations if row[4]]


@pytest.mark.parametrize("role", WITH_ORDERS)
@pytest.mark.parametrize("database", ["postgres", "template1", "copilot_live"])
def test_user_cannot_enter_another_database(role: str, database: str, admin: Connection) -> None:
    query = "SELECT 1 FROM pg_database WHERE datname = %s"
    if admin.execute(query, (database,)).fetchone() is None:
        pytest.skip(f"there is no {database} here")
    with pytest.raises(psycopg.OperationalError, match="permission denied for database"):
        connect_as(role, database)


@pytest.mark.parametrize("role", WITH_ORDERS)
def test_policies_are_the_rules(role: str, admin: Connection) -> None:
    rows = admin.execute(
        "SELECT tablename, permissive, roles::text[], cmd, qual FROM pg_policies"
        " WHERE schemaname = 'ops' AND policyname = %s ORDER BY tablename",
        (f"rows_for_{role}",),
    ).fetchall()
    assert [row[:4] for row in rows] == [
        (table, "PERMISSIVE", [user_name(role)], "SELECT") for table in sorted(TABLES)
    ]
    for *_, condition in rows:
        for tier in ("standard", "key"):
            assert (f"'{tier}'" in condition) == (tier in RULES.order_access(role).customer_tiers)
    total = admin.execute("SELECT count(*) FROM pg_policies WHERE schemaname = 'ops'").fetchone()
    assert total == (len(TABLES) * len(WITH_ORDERS),)


@pytest.mark.parametrize("role", WITH_ORDERS)
def test_policies_alone_hide_the_rows(role: str, admin: Connection, data: OrderData) -> None:
    """Without the views and their filter, as if the user could open the tables themselves."""
    tiers = RULES.order_access(role).customer_tiers
    customers = {c.id for c in data.customers if c.tier in tiers}
    orders = {o.id for o in data.orders if o.customer_id in customers}
    refunds = [r for r in data.refunds if r.order_id in orders]
    user = sql.Identifier(user_name(role))
    with admin.transaction(force_rollback=True):
        admin.execute(sql.SQL("GRANT USAGE ON SCHEMA ops TO {}").format(user))
        admin.execute(sql.SQL("SET LOCAL ROLE {}").format(user))
        row = admin.execute(
            "SELECT (SELECT count(id) FROM ops.customers), (SELECT count(id) FROM ops.orders),"
            " (SELECT count(id) FROM ops.refunds)"
        ).fetchone()
        assert row == (len(customers), len(orders), len(refunds))
        if role == "support":
            with pytest.raises(errors.InsufficientPrivilege):
                admin.execute("SELECT cost_cents FROM ops.orders")


def test_views_use_the_rights_of_the_reader(admin: Connection) -> None:
    rows = admin.execute(
        "SELECT relnamespace::regnamespace::text, relname, reloptions FROM pg_class"
        " WHERE starts_with(relnamespace::regnamespace::text, 'orders_for_')"
    ).fetchall()
    options = ["security_invoker=true", "security_barrier=true"]
    assert sorted(rows) == sorted((schema_name(r), t, options) for r in WITH_ORDERS for t in TABLES)


def test_list_of_functions_that_take_a_row_is_complete(admin: Connection) -> None:
    """A new version of PostgreSQL may have more of them."""
    rows = admin.execute(
        """
        SELECT DISTINCT p.proname FROM pg_proc p
        WHERE p.pronamespace = 'pg_catalog'::regnamespace AND p.pronargs >= 1
          AND p.pronargs - p.pronargdefaults <= 1
          AND (p.proargtypes[0] = ANY (ARRAY(
                  SELECT oid FROM pg_type WHERE typname IN ('record', 'anyelement', 'any',
                      'anynonarray', 'anycompatible', 'anycompatiblenonarray')))
               OR p.provariadic = (SELECT oid FROM pg_type WHERE typname = 'any'))
        """
    ).fetchall()
    found = {name for (name,) in rows}
    # These are allowed as a function anyway, and they give no more than the row in the view.
    harmless = {"count", "concat", "lag", "lead", "first_value", "last_value", "mode", "min", "max"}
    harmless |= {"rank", "dense_rank", "percent_rank", "cume_dist"}
    assert found - harmless <= ROW_FUNCTIONS, found - harmless - ROW_FUNCTIONS


# The limits


def test_at_most_100_rows_with_a_note() -> None:
    answer = ask("support", "SELECT id FROM orders").data
    assert len(answer["rows"]) == MAX_ROWS
    assert "first 100 rows" in answer["note"]

    exactly = ask("support", "SELECT id FROM orders LIMIT 100").data
    assert len(exactly["rows"]) == MAX_ROWS
    assert exactly["note"] is None


def test_answer_has_a_maximum_size() -> None:
    wide = ", ".join(f"concat(name, contact_email, name) AS c{i}" for i in range(30))
    answer = ask("manager", f"SELECT {wide} FROM customers")  # noqa: S608
    assert 0 < len(answer.rows) < 60
    assert "too long" in answer.data["note"]
    assert len(answer.text) < 2 * MAX_CHARACTERS

    wider = ", ".join(f"concat(name, contact_email, name) AS c{i}" for i in range(80))
    assert ask("manager", f"SELECT {wider} FROM customers").rows == []  # noqa: S608


def test_slow_query_is_stopped_and_blocks_nobody() -> None:
    """Two sessions of support work on huge joins. Meanwhile others get their answers."""

    async def work() -> tuple[list[Answer], float, int]:
        shared = resources()
        async with (
            Client(open_session(LocalProgram("support"), shared)) as first,
            Client(open_session(LocalProgram("support"), shared)) as second,
            Client(open_session(LocalProgram("support"), shared)) as third,
            Client(open_session(LocalProgram("manager"), shared)) as manager,
        ):
            start = time.monotonic()
            slow = [asyncio.create_task(send(c, HUGE_JOIN)) for c in (first, second)]
            answered = 0
            while not any(task.done() for task in slow):
                for client in (third, manager):
                    answer = await send(client, "SELECT count(*) FROM refunds")
                    assert answer.rows[0][0] > 0
                    answered += not any(task.done() for task in slow)
            return [await task for task in slow], time.monotonic() - start, answered

    stopped, seconds, answered = asyncio.run(work())

    assert all(answer.is_error for answer in stopped)
    assert "longer than 5 seconds" in stopped[0].text
    assert seconds > TIMEOUT_SECONDS - 0.5
    assert answered >= 2


def test_one_session_runs_one_query_at_a_time(admin: Connection) -> None:
    mark = 10**9 + secrets.randbelow(10**9)  # finds these queries among those of other sessions

    def running() -> int:
        row = admin.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE usename = %s AND strpos(query, %s) > 0",
            (user_name("support"), str(mark)),
        ).fetchone()
        assert row is not None
        return int(row[0])

    async def work() -> set[int]:
        async with Client(open_session(LocalProgram("support"), resources())) as client:
            query = HUGE_JOIN.replace("= 7", f"= {mark}")
            tasks = [asyncio.create_task(send(client, query)) for _ in range(5)]
            while not running():
                await asyncio.sleep(0.02)
            seen = set()
            for _ in range(50):
                seen.add(running())
                await asyncio.sleep(0.02)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            return seen

    assert max(asyncio.run(work())) == 1


@pytest.mark.parametrize("role", WITH_ORDERS)
def test_user_starts_with_the_limits(role: str) -> None:
    with connect_as(role) as connection:
        for name, value in {
            **{"default_transaction_read_only": "on", "statement_timeout": "5s"},
            **{"lock_timeout": "2s", "TimeZone": "UTC", "search_path": schema_name(role)},
            **{"temp_file_limit": "256MB", "work_mem": "16MB"},
        }.items():
            assert connection.execute("SELECT current_setting(%s)", (name,)).fetchone() == (value,)
        with pytest.raises(errors.InsufficientPrivilege):
            connection.execute("SET temp_file_limit = -1")


# The migrate job


@pytest.fixture
def scratch(monkeypatch: pytest.MonkeyPatch) -> Iterator[Connection]:
    """A new database, with names for the users that nobody else has."""
    name = f"order_test_{secrets.token_hex(4)}"
    monkeypatch.setattr(order_users, "user_name", lambda role: f"{name}_{role}")
    settings = MigrationSettings(db_name=name)
    with connect_as_admin(MigrationSettings()) as server:
        server.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            bootstrap(settings)
            apply_migrations(settings)
            with connect_as_admin(settings) as connection:
                yield connection
                apply_order_rules(connection, rules({}), {})
        finally:
            server.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def rules(access: dict[str, OrderAccess]) -> Permissions:
    nothing = OrderAccess(customer_tiers=(), can_read_cost=False)
    return RULES.model_copy(update={"order_data": {r: access.get(r, nothing) for r in RULES.roles}})


def rights(connection: Connection) -> list[tuple[Any, ...]]:
    """Everything that the job makes, as text."""
    return connection.execute(
        """
        SELECT 'policy', policyname, tablename, roles::text, qual FROM pg_policies
            WHERE schemaname = 'ops'
        UNION ALL SELECT 'grant', attrelid::regclass::text, attname, attacl::text, ''
            FROM pg_attribute WHERE attacl IS NOT NULL AND attrelid > 16384
        UNION ALL SELECT 'view', c.oid::regclass::text, c.relacl::text, c.reloptions::text,
            pg_get_viewdef(c.oid) FROM pg_class c
            WHERE c.relkind = 'v' AND c.relnamespace::regnamespace::text LIKE 'orders_for_%'
        UNION ALL SELECT 'schema', nspname, nspacl::text, '', '' FROM pg_namespace
            WHERE starts_with(nspname, 'orders_for_')
        ORDER BY 1, 2, 3, 4, 5
        """
    ).fetchall()


STANDARD = OrderAccess(customer_tiers=("standard",), can_read_cost=False)
ALL = OrderAccess(customer_tiers=("standard", "key"), can_read_cost=True)


def test_second_run_changes_nothing_and_a_changed_rule_everything(scratch: Connection) -> None:
    name_of_test = scratch.info.dbname

    def user(role: str) -> str:
        return f"{name_of_test}_{role}"

    first = rules({"support": STANDARD})
    assert apply_order_rules(scratch, first, {"support": "one"}) == ([user("support")], [])
    before = rights(scratch)
    assert len([row for row in before if row[0] == "policy"]) == len(TABLES)
    assert "cost_cents" not in str(before)

    # Somebody gives the user more. The next run takes it away.
    name = sql.Identifier(user("support"))
    for statement in (
        "GRANT SELECT ON kb.documents TO {}",
        "GRANT SELECT ON ops.orders TO {}",
        "GRANT USAGE ON SCHEMA kb TO {}",
        "GRANT pg_read_all_data TO {}",
        "ALTER ROLE {} BYPASSRLS",
        "ALTER ROLE {} SET statement_timeout = 0",
        "CREATE POLICY more ON ops.orders TO {} USING (true)",
    ):
        scratch.execute(sql.SQL(statement).format(name))
    assert rights(scratch) != before
    apply_order_rules(scratch, first, {"support": "one"})
    assert rights(scratch) == before
    row = scratch.execute(
        "SELECT rolbypassrls, 'statement_timeout=5s' = ANY (rolconfig),"
        " pg_has_role(rolname, 'pg_read_all_data', 'MEMBER'),"
        " has_table_privilege(rolname, 'kb.documents', 'SELECT')"
        " FROM pg_roles WHERE rolname = %s",
        (user("support"),),
    ).fetchone()
    assert row == (False, True, False, False)

    # Another role gets the rights, and the first one loses its user.
    done = apply_order_rules(scratch, rules({"manager": ALL}), {"manager": "two"})
    assert done == ([user("manager")], [user("support")])
    assert "support" not in str(rights(scratch))
    assert "cost_cents" in str(rights(scratch))

    assert apply_order_rules(scratch, rules({}), {}) == ([], [user("manager")])
    assert rights(scratch) == []


def test_failed_run_keeps_the_old_rules(scratch: Connection) -> None:
    apply_order_rules(scratch, rules({"support": STANDARD}), {"support": "one"})
    before = rights(scratch)

    with pytest.raises(KeyError):
        apply_order_rules(scratch, rules({"support": ALL, "manager": ALL}), {"support": "one"})

    assert rights(scratch) == before


def test_migration_can_be_undone(scratch: Connection) -> None:
    apply_order_rules(scratch, rules({"support": STANDARD}), {"support": "one"})
    settings = MigrationSettings(db_name=scratch.info.dbname)
    password = quote(settings.db_admin_password.get_secret_value(), safe="")
    engine = create_engine(
        f"postgresql+psycopg://{settings.db_admin_user}:{password}"
        f"@{settings.db_host}:{settings.db_port}/{settings.db_name}"
    )
    config = Config()
    config.set_main_option("script_location", "copilot:migrations")
    with engine.begin() as open_connection:
        config.attributes["connection"] = open_connection
        command.downgrade(config, "0008")
    engine.dispose()
    assert rights(scratch) == [row for row in rights(scratch) if row[0] == "grant"]
    row = scratch.execute(
        "SELECT bool_or(relrowsecurity) FROM pg_class WHERE relnamespace = 'ops'::regnamespace"
    ).fetchone()
    assert row == (False,)
    apply_migrations(settings)
