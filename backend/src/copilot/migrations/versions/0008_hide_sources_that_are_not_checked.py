"""Hide the rows of a live source whose access was not checked for more than 15 minutes.

Everything but the export is a live source. The export is a fixed copy, so nobody can lose access to
it after it was made. The rows that exist stay as they are, and so do their embeddings.
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE kb.source_checks (
            source     text PRIMARY KEY CHECK (source NOT IN ('', 'export')),
            checked_at timestamptz
        )
    """)
    op.execute("""
        COMMENT ON COLUMN kb.source_checks.checked_at IS
        'When the last complete check of access and removals began. NULL if there was none.'
    """)

    # A chunk gets the source of its document, in the same way as the label: the three must exist
    # together in kb.documents. So lock 2 needs no look at another table with texts.
    op.execute("ALTER TABLE kb.chunks ADD COLUMN source text")
    op.execute("""
        UPDATE kb.chunks c SET source = d.source
        FROM kb.documents d WHERE d.external_id = c.document_id
    """)
    op.execute("ALTER TABLE kb.chunks ALTER COLUMN source SET NOT NULL")
    op.execute("ALTER TABLE kb.chunks DROP CONSTRAINT chunks_document_label")
    op.execute("ALTER TABLE kb.documents DROP CONSTRAINT documents_label")
    op.execute("""
        ALTER TABLE kb.documents
            ADD CONSTRAINT documents_label UNIQUE (external_id, label, source)
    """)
    op.execute("""
        ALTER TABLE kb.chunks ADD CONSTRAINT chunks_document_label
            FOREIGN KEY (document_id, label, source)
            REFERENCES kb.documents (external_id, label, source)
            ON UPDATE CASCADE ON DELETE CASCADE
    """)

    # RESTRICTIVE means that this has to hold as well as the policy for the role. A missing time and
    # a time in the future both count as not checked.
    for table in ("documents", "chunks"):
        op.execute(f"""
            CREATE POLICY source_was_checked ON kb.{table} AS RESTRICTIVE
                FOR SELECT TO copilot_app
                USING (source = 'export' OR source IN (
                    SELECT s.source FROM kb.source_checks s
                    WHERE s.checked_at BETWEEN statement_timestamp() - interval '15 minutes'
                                           AND statement_timestamp()
                ))
        """)  # noqa: S608
    op.execute("GRANT SELECT ON kb.source_checks TO copilot_app")


def downgrade() -> None:
    for table in ("documents", "chunks"):
        op.execute(f"DROP POLICY source_was_checked ON kb.{table}")
    op.execute("ALTER TABLE kb.chunks DROP CONSTRAINT chunks_document_label")
    op.execute("ALTER TABLE kb.documents DROP CONSTRAINT documents_label")
    op.execute(
        "ALTER TABLE kb.documents ADD CONSTRAINT documents_label UNIQUE (external_id, label)"
    )
    op.execute("""
        ALTER TABLE kb.chunks ADD CONSTRAINT chunks_document_label
            FOREIGN KEY (document_id, label) REFERENCES kb.documents (external_id, label)
            ON UPDATE CASCADE ON DELETE CASCADE
    """)
    op.execute("ALTER TABLE kb.chunks DROP COLUMN source")
    op.execute("DROP TABLE kb.source_checks")
