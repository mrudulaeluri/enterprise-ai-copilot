"""Store access labels, and let copilot_app read only what the asker's role may read.

The index is emptied, because nobody knows the labels of the rows in it. The next ingest
builds it again.
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("TRUNCATE kb.chunks, kb.documents")

    # The label has no default, so a row without one is refused.
    op.execute("ALTER TABLE kb.documents ADD COLUMN label text NOT NULL CHECK (label <> '')")
    op.execute(
        "ALTER TABLE kb.documents ADD CONSTRAINT documents_label UNIQUE (external_id, label)"
    )

    # A chunk always has the label of its document: the pair must exist in kb.documents, and a
    # new label of the document is passed on to its chunks.
    op.execute("ALTER TABLE kb.chunks ADD COLUMN label text NOT NULL")
    op.execute("ALTER TABLE kb.chunks DROP CONSTRAINT chunks_document_id_fkey")
    op.execute("""
        ALTER TABLE kb.chunks ADD CONSTRAINT chunks_document_label
            FOREIGN KEY (document_id, label) REFERENCES kb.documents (external_id, label)
            ON UPDATE CASCADE ON DELETE CASCADE
    """)

    op.execute("""
        CREATE TABLE kb.label_readers (
            role  text NOT NULL CHECK (role <> ''),
            label text NOT NULL CHECK (label <> ''),
            PRIMARY KEY (role, label)
        )
    """)
    op.execute("""
        COMMENT ON TABLE kb.label_readers IS
        'A copy of permissions.yaml, made by the migrate job. Never edit it here.'
    """)

    # Without a role, current_setting returns NULL or an empty text, which matches no row.
    # The admin user owns the tables and is exempt, because ingest has to see every row.
    for table in ("documents", "chunks"):
        op.execute(f"ALTER TABLE kb.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY role_may_read_label ON kb.{table}
                FOR SELECT TO copilot_app
                USING (label IN (
                    SELECT r.label FROM kb.label_readers r
                    WHERE r.role = current_setting('copilot.role', true)
                ))
        """)  # noqa: S608

    op.execute("GRANT USAGE ON SCHEMA kb TO copilot_app")
    op.execute("GRANT SELECT ON kb.documents, kb.chunks, kb.label_readers TO copilot_app")


def downgrade() -> None:
    op.execute("REVOKE ALL ON kb.documents, kb.chunks, kb.label_readers FROM copilot_app")
    op.execute("REVOKE ALL ON SCHEMA kb FROM copilot_app")
    for table in ("documents", "chunks"):
        op.execute(f"DROP POLICY role_may_read_label ON kb.{table}")
        op.execute(f"ALTER TABLE kb.{table} DISABLE ROW LEVEL SECURITY")
    op.execute("DROP TABLE kb.label_readers")
    op.execute("ALTER TABLE kb.chunks DROP COLUMN label")
    op.execute("ALTER TABLE kb.documents DROP COLUMN label")
    op.execute("""
        ALTER TABLE kb.chunks ADD CONSTRAINT chunks_document_id_fkey
            FOREIGN KEY (document_id) REFERENCES kb.documents (external_id) ON DELETE CASCADE
    """)
