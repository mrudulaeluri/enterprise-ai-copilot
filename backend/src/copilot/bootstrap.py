"""Create the restricted database user that the API connects as.

This runs in the migrate job, before the migrations, and is safe to repeat. It is
not a Docker init script because managed databases such as Amazon RDS do not run
those. It avoids statements that need a superuser unless there is something to
repair, because the RDS admin user is not one.
"""

from psycopg import Connection, sql

# pg_roles column -> the option that switches it off. PostgreSQL superusers and
# BYPASSRLS roles skip row-level security, so the API user must be neither.
_FORBIDDEN_ATTRIBUTES = {
    "rolsuper": sql.SQL("NOSUPERUSER"),
    "rolbypassrls": sql.SQL("NOBYPASSRLS"),
    "rolcreatedb": sql.SQL("NOCREATEDB"),
    "rolcreaterole": sql.SQL("NOCREATEROLE"),
    "rolreplication": sql.SQL("NOREPLICATION"),
}


def ensure_app_role(connection: Connection, role: str, password: str) -> None:
    """Create the role if needed, set its password and remove forbidden attributes."""
    name = sql.Identifier(role)
    with connection.transaction():
        exists = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        if exists is None:
            # New roles have none of the forbidden attributes.
            connection.execute(sql.SQL("CREATE ROLE {}").format(name))

        # CREATE and ALTER ROLE do not accept bound parameters. Send a hash, quoted
        # as a literal, so the password itself never reaches the server's logs.
        password_hash = connection.pgconn.encrypt_password(
            password.encode(), role.encode(), b"scram-sha-256"
        ).decode()
        connection.execute(
            sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(name, sql.Literal(password_hash))
        )

        for column, option in _FORBIDDEN_ATTRIBUTES.items():
            enabled = connection.execute(
                sql.SQL("SELECT 1 FROM pg_roles WHERE rolname = %s AND {}").format(
                    sql.Identifier(column)
                ),
                (role,),
            ).fetchone()
            if enabled is not None:
                connection.execute(sql.SQL("ALTER ROLE {} {}").format(name, option))


def restrict_table_creation(connection: Connection, role: str) -> None:
    """Stop the role from creating schemas, tables or temporary tables in this database.

    Every role inherits what PUBLIC has, and by default PUBLIC may create temporary
    tables, so the privileges are revoked from both.
    """
    grantees = sql.SQL("PUBLIC, {}").format(sql.Identifier(role))
    database = sql.Identifier(connection.info.dbname)
    with connection.transaction():
        connection.execute(
            sql.SQL("REVOKE CREATE, TEMPORARY ON DATABASE {} FROM {}").format(database, grantees)
        )
        connection.execute(sql.SQL("REVOKE CREATE ON SCHEMA public FROM {}").format(grantees))


def restrict_connections(connection: Connection, role: str) -> None:
    """Let only this role and the owner connect to this database.

    By default PUBLIC may connect to every database. The users that query orders get the right for
    the one with the orders, see copilot.order_users.
    """
    database = sql.Identifier(connection.info.dbname)
    with connection.transaction():
        connection.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, sql.Identifier(role))
        )
        connection.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(database))


def close_other_databases(connection: Connection, role: str) -> None:
    """The same for all other databases of the server, which may be older than this rule."""
    others = connection.execute(
        "SELECT datname FROM pg_database WHERE datallowconn AND datname <> current_database()"
    ).fetchall()
    for (name,) in others:
        database = sql.Identifier(name)
        if name not in ("postgres", "template1"):
            connection.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, sql.Identifier(role))
            )
        connection.execute(
            sql.SQL("REVOKE CONNECT, TEMPORARY ON DATABASE {} FROM PUBLIC").format(database)
        )
