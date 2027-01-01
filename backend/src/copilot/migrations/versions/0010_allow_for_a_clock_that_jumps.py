"""Accept a check of a live source that lies up to 10 seconds in the future.

A clock that is set back a little, as in a virtual machine, makes a check that has just ended look
like one from the future. Without this, the source would be hidden until the clock catches up. A
check that lies further in the future still hides the source.
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def _set_policies(latest: str) -> None:
    for table in ("documents", "chunks"):
        op.execute(f"""
            ALTER POLICY source_was_checked ON kb.{table}
                USING (source = 'export' OR source IN (
                    SELECT s.source FROM kb.source_checks s
                    WHERE s.checked_at BETWEEN statement_timestamp() - interval '15 minutes'
                                           AND {latest}
                ))
        """)  # noqa: S608


def upgrade() -> None:
    _set_policies("statement_timestamp() + interval '10 seconds'")


def downgrade() -> None:
    _set_policies("statement_timestamp()")
