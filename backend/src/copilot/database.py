"""Database connections: a pool for the API, and one connection for the admin jobs.

The API always connects as the restricted application user.
"""

import psycopg
from fastapi import Request
from psycopg import AsyncConnection, Connection
from psycopg.rows import TupleRow
from psycopg_pool import AsyncConnectionPool

from copilot.config import APP_ROLE, MigrationSettings, Settings

type DatabasePool = AsyncConnectionPool[AsyncConnection[TupleRow]]


def create_pool(settings: Settings) -> DatabasePool:
    """Build a closed pool. Opening it does not require the database to be up."""
    return AsyncConnectionPool(
        kwargs={
            "host": settings.db_host,
            "port": settings.db_port,
            "dbname": settings.db_name,
            "user": APP_ROLE,
            "password": settings.db_app_password.get_secret_value(),
            "application_name": "copilot-api",
            "connect_timeout": 2,
        },
        min_size=1,
        max_size=10,
        open=False,
        # Replace connections that died while idle, such as after a restart.
        check=AsyncConnectionPool.check_connection,
        # The pool doubles its delay after each failed attempt. Giving up early
        # keeps that delay short, and the next request starts a new attempt.
        reconnect_timeout=5,
    )


def get_pool(request: Request) -> DatabasePool:
    """FastAPI dependency that returns the pool opened at startup."""
    pool: DatabasePool = request.app.state.pool
    return pool


def connect_as_admin(settings: MigrationSettings) -> Connection:
    """For ingest and for measurements. The API never gets the settings for this."""
    return psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=settings.db_admin_user,
        password=settings.db_admin_password.get_secret_value(),
        connect_timeout=10,
        autocommit=True,
    )
