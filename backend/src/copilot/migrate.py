"""Prepare the database: create the application user, then apply the migrations.

Run with: python -m copilot.migrate
"""

import logging

import psycopg
from alembic import command
from alembic.config import Config
from sqlalchemy import URL, create_engine

from copilot.bootstrap import ensure_app_role, restrict_table_creation
from copilot.config import APP_ROLE, MigrationSettings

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
        connection.execute("ALTER ROLE copilot_app BYPASSRLS")


def apply_migrations(settings: MigrationSettings) -> None:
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
        command.upgrade(config, "head")
    engine.dispose()


def main() -> None:
    settings = MigrationSettings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    bootstrap(settings)
    logger.info("Database user %s is ready", APP_ROLE)
    apply_migrations(settings)
    logger.info("Migrations are up to date")


if __name__ == "__main__":
    main()
