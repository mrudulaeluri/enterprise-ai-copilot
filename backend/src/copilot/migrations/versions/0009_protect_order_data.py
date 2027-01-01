"""Switch on row-level security for the order tables, and close large objects.

The policies, the views and the rights are not here. The migrate job makes them from
permissions.yaml after each start, see copilot.order_users. Until then nobody but the admin user can
read a row.
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_TABLES = ("customers", "orders", "refunds")

# By default every user may create large objects, also one that can write nothing else.
_LARGE_OBJECTS = (
    "lo_creat(integer)",
    "lo_create(oid)",
    "lo_from_bytea(oid, bytea)",
    "lo_put(oid, bigint, bytea)",
    "lo_open(oid, integer)",
    "lowrite(integer, bytea)",
    "lo_truncate(integer, integer)",
    "lo_truncate64(integer, bigint)",
    "lo_unlink(oid)",
    "loread(integer, integer)",
    "lo_get(oid)",
    "lo_get(oid, bigint, integer)",
)


def upgrade() -> None:
    for table in _TABLES:
        op.execute(f"ALTER TABLE ops.{table} ENABLE ROW LEVEL SECURITY")
    for function in _LARGE_OBJECTS:
        op.execute(f"REVOKE EXECUTE ON FUNCTION pg_catalog.{function} FROM PUBLIC")


def downgrade() -> None:
    for function in _LARGE_OBJECTS:
        op.execute(f"GRANT EXECUTE ON FUNCTION pg_catalog.{function} TO PUBLIC")
    op.execute("""
        DO $$
        DECLARE item record;
        BEGIN
            FOR item IN SELECT nspname FROM pg_namespace WHERE starts_with(nspname, 'orders_for_')
            LOOP EXECUTE format('DROP SCHEMA %I CASCADE', item.nspname); END LOOP;
            FOR item IN SELECT tablename, policyname FROM pg_policies WHERE schemaname = 'ops'
            LOOP EXECUTE format('DROP POLICY %I ON ops.%I', item.policyname, item.tablename);
            END LOOP;
        END $$
    """)
    for table in _TABLES:
        op.execute(f"ALTER TABLE ops.{table} DISABLE ROW LEVEL SECURITY")
