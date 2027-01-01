"""The database users that query orders: one for each role that may read any.

The migrate job runs this. All rights come from permissions.yaml, and whatever else such a user had
in this database is taken away first. A role without access to orders gets no user.

copilot.role, the setting that search uses, plays no part here. Any SQL could change it, and the SQL
for orders is written by a language model. So the user itself decides what can be read:

- Rows: a policy on each table, for this user only.
- Columns: a right for each single column. The internal cost is not among those of support.
- The user reads through views in a schema of its own. They have only the allowed columns, so
  SELECT * works, and they filter the rows once more. They run with the rights of the user.

docs/tools.md explains the locks.
"""

import logging
from collections.abc import Mapping

from psycopg import Connection, sql

from copilot.bootstrap import ensure_app_role
from copilot.order_data import SCHEMA, TABLES, readable_columns, schema_name, user_name
from copilot.permissions import OrderAccess, Permissions

logger = logging.getLogger(__name__)

_LOCK = 7_310_303  # any number that no other job uses

# A session starts with these. They are limits and no locks, because a user can change most of them.
# Only the admin can change the one for temporary files.
_SETTINGS = {
    "default_transaction_read_only": "on",
    "statement_timeout": "5s",
    "lock_timeout": "2s",
    "idle_in_transaction_session_timeout": "10s",
    "timezone": "UTC",
    "datestyle": "ISO",
    "work_mem": "16MB",
    "max_parallel_workers_per_gather": "0",
    "jit": "off",
    "temp_file_limit": "256MB",
}
_CONNECTIONS = 20

# Which rows belong to customers of the allowed tiers. t is the table that is read.
_ROWS = {
    "customers": "t.tier = ANY ({tiers})",
    "orders": """t.customer_id IN (
        SELECT c.id FROM ops.customers c WHERE c.tier = ANY ({tiers}))""",
    "refunds": """t.order_id IN (
        SELECT o.id FROM ops.orders o JOIN ops.customers c ON c.id = o.customer_id
        WHERE c.tier = ANY ({tiers}))""",
}


def apply_order_rules(
    connection: Connection, permissions: Permissions, passwords: Mapping[str, str]
) -> tuple[list[str], list[str]]:
    """Make the users, their rights and their views equal to the rules, in one transaction.

    passwords has one for each role that may read orders. Returns the users that exist now, and
    those that were removed.
    """
    access = {role: permissions.order_access(role) for role in permissions.roles}
    wanted = {role: rules for role, rules in access.items() if rules.customer_tiers}
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))
        existing = connection.execute(
            "SELECT rolname FROM pg_roles WHERE starts_with(rolname, %s) ORDER BY 1",
            (user_name(""),),
        ).fetchall()
        removed = [name for (name,) in existing if name not in map(user_name, wanted)]
        for name in removed:
            _remove_user(connection, name)
        for role, rules in wanted.items():
            ensure_app_role(connection, user_name(role), passwords[role])
            _set_rights(connection, role, rules)
    return [user_name(role) for role in wanted], removed


def _remove_user(connection: Connection, name: str) -> None:
    schema = schema_name(name.removeprefix(user_name("")))
    connection.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
    # This removes its rights and its policies too.
    connection.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(name)))
    connection.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))


def _set_rights(connection: Connection, role: str, access: OrderAccess) -> None:
    user, views = sql.Identifier(user_name(role)), sql.Identifier(schema_name(role))

    # Start from nothing: no membership, no own setting, no right and no policy.
    groups = connection.execute(
        "SELECT roleid::regrole::text FROM pg_auth_members WHERE member = %s::regrole",
        (user_name(role),),
    ).fetchall()
    for (group,) in groups:
        connection.execute(sql.SQL("REVOKE {} FROM {}").format(sql.SQL(group), user))
    connection.execute(sql.SQL("DROP OWNED BY {}").format(user))
    connection.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(views))
    connection.execute(sql.SQL("ALTER ROLE {} RESET ALL").format(user))

    connection.execute(
        sql.SQL("ALTER ROLE {} CONNECTION LIMIT {}").format(user, sql.Literal(_CONNECTIONS))
    )
    for name, value in _SETTINGS.items():
        connection.execute(
            sql.SQL("ALTER ROLE {} SET {} = {}").format(
                user, sql.Identifier(name), sql.Literal(value)
            )
        )
    connection.execute(sql.SQL("ALTER ROLE {} SET search_path = {}").format(user, views))

    database = sql.Identifier(connection.info.dbname)
    connection.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, user))
    connection.execute(sql.SQL("CREATE SCHEMA {}").format(views))
    connection.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(views, user))

    tiers = sql.SQL("ARRAY[{}]").format(
        sql.SQL(", ").join(sql.Literal(tier) for tier in access.customer_tiers)
    )
    for table in TABLES:
        source, view = sql.Identifier(SCHEMA, table), sql.Identifier(schema_name(role), table)
        columns = sql.SQL(", ").join(
            sql.Identifier(column.name) for column in readable_columns(table, access)
        )
        rows = sql.SQL(_ROWS[table]).format(tiers=tiers)
        policy_rows = sql.SQL(_ROWS[table].replace("t.", "", 1)).format(tiers=tiers)
        connection.execute(
            sql.SQL("CREATE POLICY {} ON {} FOR SELECT TO {} USING ({})").format(
                sql.Identifier(f"rows_for_{role}"), source, user, policy_rows
            )
        )
        # The user has no right to use the schema of the tables. This is for the views, which
        # check the rights of the user that reads them.
        connection.execute(sql.SQL("GRANT SELECT ({}) ON {} TO {}").format(columns, source, user))
        connection.execute(
            sql.SQL(
                "CREATE VIEW {} WITH (security_invoker = true, security_barrier = true) AS"
                " SELECT {} FROM {} t WHERE {}"
            ).format(view, columns, source, rows)
        )
        connection.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(view, user))
