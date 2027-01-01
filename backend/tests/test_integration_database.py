"""Integration tests against the local stack. Start it with "make up" first."""

import secrets
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import Connection, errors, sql

from copilot.bootstrap import ensure_app_role
from copilot.config import APP_ROLE, MigrationSettings, Settings

pytestmark = pytest.mark.integration


def connect(settings: Settings, user: str, password: str) -> Connection:
    return psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=user,
        password=password,
        connect_timeout=5,
        autocommit=True,
    )


@pytest.fixture
def app_connection() -> Iterator[Connection]:
    """A connection as copilot_app, the user the API connects as."""
    settings = Settings()
    with connect(settings, APP_ROLE, settings.db_app_password.get_secret_value()) as connection:
        yield connection


@pytest.fixture
def admin_connection() -> Iterator[Connection]:
    settings = MigrationSettings()
    with connect(
        settings, settings.db_admin_user, settings.db_admin_password.get_secret_value()
    ) as connection:
        yield connection


@pytest.mark.parametrize(
    "attribute", ["rolsuper", "rolbypassrls", "rolcreatedb", "rolcreaterole", "rolreplication"]
)
def test_app_user_lacks_attribute(app_connection: Connection, attribute: str) -> None:
    row = app_connection.execute(
        sql.SQL("SELECT current_user, {} FROM pg_roles WHERE rolname = current_user").format(
            sql.Identifier(attribute)
        )
    ).fetchone()

    assert row == ("copilot_app", False)


def test_app_user_is_not_a_member_of_any_role(app_connection: Connection) -> None:
    """Membership in a stronger role would get around the limits above."""
    row = app_connection.execute(
        "SELECT count(*) FROM pg_auth_members WHERE member = current_user::regrole"
    ).fetchone()

    assert row == (0,)


def test_app_user_owns_no_tables(app_connection: Connection) -> None:
    row = app_connection.execute(
        "SELECT count(*) FROM pg_class WHERE relowner = current_user::regrole"
    ).fetchone()

    assert row == (0,)


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE TABLE public.not_allowed (id int)",
        "CREATE TEMPORARY TABLE not_allowed (id int)",
        "CREATE SCHEMA not_allowed",
        "CREATE DATABASE not_allowed",
        "CREATE ROLE not_allowed",
        "ALTER ROLE copilot_app BYPASSRLS",
    ],
)
def test_app_user_is_refused(app_connection: Connection, statement: str) -> None:
    with pytest.raises(errors.InsufficientPrivilege):
        app_connection.execute(statement.encode())


def test_vector_distance_query(app_connection: Connection) -> None:
    rows = app_connection.execute(
        """
        SELECT name, embedding <-> '[0,0]' AS distance
        FROM (VALUES ('far', '[6,8]'::vector), ('near', '[3,4]'::vector)) AS t (name, embedding)
        ORDER BY distance
        """
    ).fetchall()

    assert rows == [("near", 5.0), ("far", 10.0)]


def test_bootstrap_is_repeatable_and_quotes_the_password(admin_connection: Connection) -> None:
    """Uses a throwaway role, so copilot_app is left alone."""
    role = f"bootstrap_test_{secrets.token_hex(4)}"
    tricky = f'it\'s "quoted" \\ $$ {{}} %s; -- {secrets.token_hex(4)}'
    try:
        ensure_app_role(admin_connection, role, "replaced by the second run")
        admin_connection.execute(
            sql.SQL("ALTER ROLE {} SUPERUSER BYPASSRLS CREATEDB").format(sql.Identifier(role))
        )

        ensure_app_role(admin_connection, role, tricky)

        # Nobody may connect without this right, see restrict_connections.
        database = sql.Identifier(Settings().db_name)
        admin_connection.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, sql.Identifier(role))
        )
        with connect(Settings(), role, tricky) as connection:
            row = connection.execute(
                "SELECT rolsuper, rolbypassrls, rolcreatedb FROM pg_roles"
                " WHERE rolname = current_user"
            ).fetchone()
        assert row == (False, False, False)
    finally:
        admin_connection.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
        admin_connection.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
