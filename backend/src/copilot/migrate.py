"""Prepare the database: create the application user, apply the migrations, copy the rules.

Run with: python -m copilot.migrate
"""

import logging

import psycopg
from alembic import command
from alembic.config import Config
from psycopg import Connection
from sqlalchemy import URL, create_engine

from copilot.bootstrap import ensure_app_role, restrict_table_creation
from copilot.config import APP_ROLE, MigrationSettings
from copilot.database import connect_as_admin
from copilot.permissions import Permissions, load_permissions

logger = logging.getLogger(__name__)


def bootstrap(settings: MigrationSettings) -> None:
    with psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=settings.db_admin_user,
        password=settings.db_admin_password.get_secret_value(),
        connect_timeout=10,
        autocommit=True,
    ) as connection:
        ensure_app_role(connection, APP_ROLE, settings.db_app_password.get_secret_value())
        restrict_table_creation(connection, APP_ROLE)


def apply_migrations(settings: MigrationSettings, revision: str = "head") -> None:
    url = URL.create(
        "postgresql+psycopg",
        username=settings.db_admin_user,
        password=settings.db_admin_password.get_secret_value(),
        host=settings.db_host,
        port=settings.db_port,
        database=settings.db_name,
    )
    config = Config()
    config.set_main_option("script_location", "copilot:migrations")
    engine = create_engine(url)
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, revision)
    engine.dispose()


def copy_label_rules(connection: Connection, permissions: Permissions) -> tuple[int, int]:
    """Make kb.label_readers equal to the rules. Returns how many rows were added and removed."""
    pairs = [(role, label) for label, roles in permissions.readers.items() for role in roles]
    values = {"roles": [role for role, _ in pairs], "labels": [label for _, label in pairs]}
    with connection.transaction():
        connection.execute("LOCK TABLE kb.label_readers IN SHARE ROW EXCLUSIVE MODE")
        removed = connection.execute(
            """
            DELETE FROM kb.label_readers WHERE (role, label) NOT IN (
                SELECT * FROM unnest(%(roles)s::text[], %(labels)s::text[])
            )
            """,
            values,
        ).rowcount
        added = connection.execute(
            """
            INSERT INTO kb.label_readers (role, label)
            SELECT * FROM unnest(%(roles)s::text[], %(labels)s::text[])
            ON CONFLICT DO NOTHING
            """,
            values,
        ).rowcount
    return added, removed


def main() -> None:
    settings = MigrationSettings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    bootstrap(settings)
    logger.info("Database user %s is ready", APP_ROLE)
    apply_migrations(settings)
    logger.info("Migrations are up to date")
    with connect_as_admin(settings) as connection:
        added, removed = copy_label_rules(connection, load_permissions())
    logger.info("Label rules are up to date, %d added, %d removed", added, removed)


if __name__ == "__main__":
    main()
