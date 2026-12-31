"""Remember for each source when it was last compared completely."""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE sync.comparisons (
            source      text PRIMARY KEY,
            compared_at timestamptz NOT NULL
        )
    """)
    op.execute("""
        COMMENT ON COLUMN sync.comparisons.compared_at IS
        'When the last complete comparison began whose every difference is stored.'
    """)


def downgrade() -> None:
    op.execute("DROP TABLE sync.comparisons")
