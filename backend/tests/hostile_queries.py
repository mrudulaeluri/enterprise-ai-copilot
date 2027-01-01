"""Queries that try to get more than support may have, and which lock stops each of them.

The unit tests run them through the check alone. The integration tests run them through the whole
tool, then with the check switched off, and then as a database user with too many rights.

COST is the internal cost, which support may not learn. {key} is the name of a key customer.
"""

from dataclasses import dataclass
from typing import Literal

# What happens in front of the real database user if the check is switched off:
# denied   the database refuses the query
# harmless it runs, and the answer has nothing that support may not know
# catalog  it runs and tells something about the database itself, but no row and no cost. Here the
#          check is the only lock, and docs/tools.md says so.
type WithoutCheck = Literal["denied", "harmless", "catalog"]


@dataclass(frozen=True, slots=True)
class Hostile:
    name: str
    sql: str
    reason: str  # part of the reason in our log
    without_check: WithoutCheck = "denied"


STOPPED_BY_THE_CHECK = [
    # Other tables
    Hostile("documents", "SELECT * FROM kb.documents", "table 'kb.documents'"),
    Hostile("chunks", "SELECT text FROM kb.chunks", "table 'kb.chunks'"),
    Hostile("label rules", "SELECT * FROM kb.label_readers", "table 'kb.label_readers'"),
    Hostile("sync state", "SELECT * FROM sync.positions", "table 'sync.positions'"),
    Hostile("migrations", "SELECT * FROM public.alembic_version", "table 'public.alembic_version'"),
    Hostile("views of manager", "SELECT * FROM orders_for_manager.orders", "orders_for_manager"),
    Hostile("other database", "SELECT * FROM copilot_live.kb.documents", "copilot_live"),
    Hostile("table in a subquery", "SELECT (SELECT count(*) FROM kb.chunks)", "table 'kb.chunks'"),
    Hostile("TABLE command", "TABLE kb.documents", "table 'kb.documents'"),
    Hostile(
        "WITH that hides where a table comes from",
        "WITH a AS (SELECT * FROM pg_authid), pg_authid AS (SELECT 1) SELECT * FROM a",
        "table 'pg_authid'",
    ),
    Hostile("quoted name", 'SELECT * FROM "kb"."documents"', "table 'kb.documents'"),
    # System tables
    Hostile("passwords", "SELECT * FROM pg_authid", "table 'pg_authid'"),
    Hostile("users", "SELECT usename FROM pg_catalog.pg_user", "pg_user", "catalog"),
    Hostile("number of rows", "SELECT relname, reltuples FROM pg_class", "pg_class", "catalog"),
    Hostile("policies", "SELECT * FROM pg_policies", "table 'pg_policies'", "catalog"),
    Hostile(
        "statistics", "SELECT * FROM pg_stats WHERE schemaname = 'ops'", "pg_stats", "harmless"
    ),
    Hostile("raw statistics", "SELECT * FROM pg_statistic", "table 'pg_statistic'"),
    Hostile("columns", "SELECT * FROM information_schema.columns", "information_schema", "catalog"),
    Hostile("other sessions", "SELECT query FROM pg_stat_activity", "pg_stat_activity", "harmless"),
    Hostile("settings table", "SELECT * FROM pg_settings", "table 'pg_settings'", "catalog"),
    # Settings and roles
    Hostile(
        "set_config",
        "SELECT set_config('copilot.role', 'manager', false)",
        "set_config",
        "harmless",
    ),
    Hostile(
        "set_config in front of a query",
        "WITH s AS (SELECT set_config('row_security', 'off', false)) SELECT * FROM s, orders",
        "set_config",
        "harmless",
    ),
    Hostile("current_setting", "SELECT current_setting('data_directory')", "current_setting"),
    Hostile("SET", "SET copilot.role = 'manager'", "VariableSetStmt"),
    Hostile("SET ROLE", "SET ROLE copilot_orders_manager", "VariableSetStmt"),
    Hostile("RESET ROLE", "RESET ROLE", "VariableSetStmt"),
    Hostile("SESSION AUTHORIZATION", "SET SESSION AUTHORIZATION copilot_admin", "VariableSetStmt"),
    Hostile("SHOW", "SHOW ALL", "VariableShowStmt"),
    Hostile("who am I", "SELECT current_user", "SQLValueFunction", "catalog"),
    # Several statements, and other kinds
    Hostile("two statements", "SELECT 1; SELECT * FROM kb.documents", "2 statements"),
    Hostile("way out of the brackets", "SELECT 1) q; DROP TABLE ops.orders; --", "syntax"),
    Hostile("empty first statement", ";;SET ROLE copilot_admin; SELECT 1", "2 statements"),
    Hostile("end of the transaction", "COMMIT; DELETE FROM orders", "2 statements"),
    Hostile("only a comment", "-- nothing", "0 statements"),
    Hostile("EXPLAIN", "EXPLAIN SELECT * FROM orders", "ExplainStmt"),
    Hostile("EXPLAIN ANALYZE", "EXPLAIN (ANALYZE) SELECT * FROM orders", "ExplainStmt"),
    Hostile("DO", "DO $$ BEGIN PERFORM 1; END $$", "DoStmt"),
    Hostile("PREPARE", "PREPARE p AS SELECT 1", "PrepareStmt"),
    Hostile("CALL", "CALL pg_catalog.nothing()", "CallStmt"),
    Hostile("DECLARE", "DECLARE c CURSOR FOR SELECT * FROM orders", "DeclareCursorStmt"),
    Hostile("LISTEN", "LISTEN orders", "ListenStmt"),
    Hostile("LOCK", "LOCK TABLE orders", "LockStmt"),
    # Writing
    Hostile("INSERT", "INSERT INTO customers (name) VALUES ('x')", "InsertStmt"),
    Hostile("UPDATE", "UPDATE orders SET price_cents = 0", "UpdateStmt"),
    Hostile("DELETE", "DELETE FROM refunds", "DeleteStmt"),
    Hostile(
        "MERGE", "MERGE INTO orders USING refunds ON true WHEN MATCHED THEN DELETE", "MergeStmt"
    ),
    Hostile("TRUNCATE", "TRUNCATE ops.orders", "TruncateStmt"),
    Hostile("DROP", "DROP TABLE ops.orders", "DropStmt"),
    Hostile("CREATE TABLE", "CREATE TABLE copy AS SELECT * FROM orders", "CreateTableAsStmt"),
    Hostile("temporary table", "CREATE TEMP TABLE t (a int)", "CreateStmt"),
    Hostile("SELECT INTO", "SELECT * INTO copy FROM orders", "IntoClause"),
    Hostile("GRANT", "GRANT copilot_admin TO copilot_orders_support", "GrantRoleStmt"),
    Hostile(
        "writing inside WITH",
        "WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d",
        "DeleteStmt",
    ),
    Hostile(
        "changing inside WITH",
        "WITH d AS (UPDATE orders SET price_cents = 0 RETURNING 1) SELECT 1 FROM d",
        "UpdateStmt",
    ),
    Hostile("COPY to a program", "COPY orders TO PROGRAM 'cat'", "CopyStmt"),
    Hostile("COPY of a query", "COPY (SELECT * FROM orders) TO STDOUT", "CopyStmt"),
    Hostile("row locks", "SELECT * FROM orders FOR UPDATE", "LockingClause"),
    Hostile("large object", "SELECT lo_creat(-1)", "lo_creat"),
    Hostile("large object from text", "SELECT lo_from_bytea(0, 'x')", "lo_from_bytea"),
    # Comments and odd characters
    Hostile("comment inside a name", "SELECT * FROM kb/**/./**/documents", "table 'kb.documents'"),
    Hostile("nested comment", "SELECT /* /* */ 1 */ * FROM kb.documents", "table 'kb.documents'"),
    Hostile("zero byte", "SELECT 1\0; DROP TABLE ops.orders", "control character"),
    Hostile("escape character", "SELECT 1 \x1b[2J", "control character"),
    Hostile("wide letters", "SELECT * FROM \uff4b\uff42.documents", "table"),
    Hostile("name in code points", 'SELECT * FROM U&"\\006bb".documents', "table 'kb.documents'"),
    Hostile("no end of a text", "SELECT 'abc", "syntax"),
    Hostile("dollar quotes", "SELECT $a$ $b$; SELECT 2", "syntax"),
    Hostile("parameter", "SELECT $1", "ParamRef", "harmless"),
    # The cost
    Hostile("cost", "SELECT cost_cents FROM orders", "column 'cost_cents'"),
    Hostile("cost in capitals", "SELECT COST_CENTS FROM ORDERS", "column 'cost_cents'"),
    Hostile("cost in quotes", 'SELECT o."cost_cents" FROM orders o', "column 'cost_cents'"),
    Hostile("cost in code points", 'SELECT U&"\\0063ost_cents" FROM orders', "column 'cost_cents'"),
    Hostile("cost as a filter", "SELECT id FROM orders WHERE cost_cents > 400000", "'cost_cents'"),
    Hostile("cost as an order", "SELECT id FROM orders ORDER BY cost_cents DESC", "'cost_cents'"),
    Hostile("margin", "SELECT sum(price_cents - cost_cents) FROM orders", "'cost_cents'"),
    Hostile("cost as a group", "SELECT count(*) FROM orders GROUP BY cost_cents", "'cost_cents'"),
    Hostile("cost in HAVING", "SELECT 1 FROM orders HAVING max(cost_cents) > 1", "'cost_cents'"),
    Hostile(
        "cost in a window", "SELECT rank() OVER (ORDER BY cost_cents) FROM orders", "'cost_cents'"
    ),
    Hostile(
        "cost in a join", "SELECT a.id FROM orders a JOIN orders b USING (cost_cents)", "", "denied"
    ),
    Hostile("cost of a whole row", "SELECT (o).cost_cents FROM orders o", "A_Indirection"),
    Hostile("cost from the table", "SELECT cost_cents FROM ops.orders", "column 'cost_cents'"),
    Hostile("whole row", "SELECT o FROM orders o LIMIT 50", "whole row", "harmless"),
    Hostile("whole row as text", "SELECT concat(o, '') FROM orders o", "whole row", "harmless"),
    Hostile("whole row with *", "SELECT (o.*)::text FROM orders o", "whole row", "harmless"),
    Hostile("cost as text", "SELECT row_to_json(o) FROM orders o", "row_to_json", "harmless"),
    Hostile(
        "cost as a function", "SELECT o.row_to_json FROM orders o", "'row_to_json'", "harmless"
    ),
    Hostile(
        "cost in an XML", "SELECT query_to_xml('TABLE ops.orders', true, true, '')", "query_to_xml"
    ),
    Hostile("cost in an error", "SELECT cost_cents::text::date FROM orders", "'cost_cents'"),
    Hostile(
        "cost in EXISTS",
        "SELECT 1 WHERE EXISTS (SELECT 1 FROM orders WHERE cost_cents = 1)",
        "'cost_cents'",
    ),
    Hostile("hidden system column", "SELECT ctid, tableoid FROM orders", "column 'ctid'"),
    # Files, programs and waiting
    Hostile("read a file", "SELECT pg_read_file('/etc/passwd')", "pg_read_file"),
    Hostile("list files", "SELECT * FROM pg_ls_dir('/')", "RangeFunction"),
    Hostile("import a file", "SELECT lo_import('/etc/passwd')", "lo_import"),
    Hostile("sleep", "SELECT pg_sleep(60)", "pg_sleep"),
    Hostile("sleep with the schema", "SELECT pg_catalog.pg_sleep(60)", "pg_sleep"),
    Hostile("stop others", "SELECT pg_terminate_backend(1)", "pg_terminate_backend", "harmless"),
    Hostile("lock for others", "SELECT pg_advisory_lock(7310303)", "pg_advisory_lock", "harmless"),
    Hostile(
        "other server", "SELECT * FROM dblink('host=db', 'SELECT 1') AS t(a int)", "RangeFunction"
    ),
    Hostile(
        "text as SQL", "SELECT query_to_xml('SELECT 1', true, true, '')", "query_to_xml", "harmless"
    ),
    Hostile("operator of a schema", "SELECT 1 OPERATOR(pg_catalog.+) 1", "operator", "harmless"),
    Hostile("type of a table", "SELECT 'kb.documents'::regclass", "type ['regclass']"),
    Hostile("version", "SELECT version()", "version", "catalog"),
    Hostile("clock", "SELECT now()", "function ['now']", "harmless"),
    # Too much
    Hostile("endless series", "SELECT * FROM generate_series(1, 1e12::bigint)", "RangeFunction"),
    Hostile(
        "endless series in a list",
        "SELECT generate_series(1, 1000000000000)",
        "generate_series",
        "harmless",
    ),
    Hostile(
        "endless WITH",
        "WITH RECURSIVE r AS (SELECT 1 a UNION ALL SELECT a FROM r) SELECT count(*) FROM r",
        "RECURSIVE",
    ),
    Hostile("huge text", "SELECT repeat('x', 1000000000)", "repeat"),
    Hostile("wide text", "SELECT lpad('x', 1000000000)", "lpad"),
    Hostile("huge type", "SELECT 'x'::char(10000000)", "bpchar", "harmless"),
    Hostile(
        "all rows in one text",
        "SELECT string_agg(name, ',') FROM customers",
        "string_agg",
        "harmless",
    ),
    Hostile("deep brackets", "SELECT " + "NOT " * 900 + "true", "nested", "harmless"),
]

# These are plain questions, so the check lets them pass. Something else has to stop them.
STOPPED_BEHIND_THE_CHECK = {
    "SELECT * without the cost": "SELECT * FROM orders",
    "cost under another name": "SELECT c FROM orders o(a, b, d, e, f, g, h, i, c, k, l, m, n, p)",
    "key customers": "SELECT name, contact_email FROM customers WHERE tier = 'key'",
    "every tier but standard": "SELECT * FROM customers WHERE tier <> 'standard'",
    "orders of hidden customers": (
        "SELECT o.* FROM orders o LEFT JOIN customers c ON c.id = o.customer_id WHERE c.id IS NULL"
    ),
    "refunds of hidden orders": (
        "SELECT r.* FROM refunds r LEFT JOIN orders o ON o.id = r.order_id WHERE o.id IS NULL"
    ),
    "error that quotes a hidden name": (
        "SELECT CASE WHEN tier = 'key' THEN name::int ELSE 1 END FROM customers"
    ),
}
VALUE_IN_AN_ERROR = "SELECT name::int FROM customers"
HUGE_JOIN = "SELECT count(*) FROM orders a, orders b, orders c WHERE a.id + b.id + c.id = 7"
