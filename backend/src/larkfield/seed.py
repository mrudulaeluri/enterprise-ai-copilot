"""Fill the ops tables with Larkfield's synthetic orders, replacing what is there.

Run with: python -m larkfield.seed

It connects as the admin user, because copilot_app has no access to these tables. All
changes happen in one transaction, and repeating the command gives the same rows.
"""

import logging
import sys
from collections.abc import Sequence
from dataclasses import astuple, fields

import psycopg
from psycopg import Connection, sql

from copilot.config import MigrationSettings
from larkfield.company import load_company_data
from larkfield.orders import CustomerRow, OrderData, OrderRow, RefundRow, check_orders, generate

logger = logging.getLogger(__name__)


def load(connection: Connection, rows: OrderData) -> None:
    """Replace the content of the three tables in one transaction."""
    with connection.transaction():
        connection.execute("TRUNCATE ops.refunds, ops.orders, ops.customers")
        _copy(connection, "customers", CustomerRow, rows.customers)
        _copy(connection, "orders", OrderRow, rows.orders)
        _copy(connection, "refunds", RefundRow, rows.refunds)


def _copy(
    connection: Connection,
    table: str,
    row_type: type[CustomerRow | OrderRow | RefundRow],
    rows: Sequence[CustomerRow | OrderRow | RefundRow],
) -> None:
    columns = sql.SQL(", ").join(sql.Identifier(field.name) for field in fields(row_type))
    statement = sql.SQL("COPY {} ({}) FROM STDIN").format(sql.Identifier("ops", table), columns)
    with connection.cursor() as cursor, cursor.copy(statement) as copy:
        for row in rows:
            copy.write_row(astuple(row))


def main() -> int:
    settings = MigrationSettings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    if settings.environment == "production":
        logger.error("Refusing to run: this command replaces all orders with synthetic data")
        return 1

    data = load_company_data()
    rows = generate(data)
    problems = check_orders(rows, data.company.as_of)
    if problems:
        logger.error("The generated data is not consistent: %s", "; ".join(problems[:10]))
        return 1

    with psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=settings.db_admin_user,
        password=settings.db_admin_password.get_secret_value(),
        connect_timeout=10,
        autocommit=True,
    ) as connection:
        load(connection, rows)
    logger.info(
        "Loaded %d customers, %d orders and %d refunds",
        len(rows.customers),
        len(rows.orders),
        len(rows.refunds),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
