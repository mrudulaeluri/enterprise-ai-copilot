"""Make room for the vectors of e5-base-v2, which have 768 numbers instead of 384.

The index is emptied, because vectors of different models cannot be compared. The next ingest
builds it again in one transaction. Until then search finds nothing, never something wrong.
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    _empty_with_dimension(768)


def downgrade() -> None:
    _empty_with_dimension(384)


def _empty_with_dimension(dimension: int) -> None:
    op.execute("TRUNCATE kb.chunks, kb.documents")
    op.execute(f"ALTER TABLE kb.chunks ALTER COLUMN embedding TYPE vector({dimension})")
