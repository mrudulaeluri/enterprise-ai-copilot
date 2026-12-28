"""Create the kb schema with the documents and chunks that search reads.

copilot_app gets no access here. Search does not look at the asker's role yet, so the API
must not be able to use it.
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA kb")
    op.execute("REVOKE ALL ON SCHEMA kb FROM PUBLIC")

    op.execute("""
        CREATE TABLE kb.documents (
            external_id  text PRIMARY KEY,
            kind         text NOT NULL CHECK (kind IN ('document', 'thread', 'channel_day')),
            title        text NOT NULL,
            container    text NOT NULL,
            authors      text[] NOT NULL CHECK (cardinality(authors) > 0),
            created_at   timestamptz NOT NULL,
            updated_at   timestamptz NOT NULL,
            status       text NOT NULL CHECK (status IN ('active', 'superseded')),
            content_hash text NOT NULL
        )
    """)
    op.execute("COMMENT ON COLUMN kb.documents.container IS 'The folder or the Slack channel'")
    op.execute("""
        COMMENT ON COLUMN kb.documents.content_hash IS
        'Covers the source, the model and the chunk settings. Ingest skips equal ones.'
    """)

    # There is no index on the embedding on purpose. An exact scan of a few thousand chunks
    # is fast, and an approximate index would lose results once filters are added.
    op.execute("""
        CREATE TABLE kb.chunks (
            id                 text PRIMARY KEY,
            document_id        text NOT NULL
                               REFERENCES kb.documents (external_id) ON DELETE CASCADE,
            position           integer NOT NULL CHECK (position >= 0),
            heading            text NOT NULL,
            text               text NOT NULL,
            message_timestamps text[] NOT NULL,
            token_count        integer NOT NULL CHECK (token_count > 0),
            embedding_model    text NOT NULL,
            embedding          vector(384) NOT NULL,
            CONSTRAINT chunks_position UNIQUE (document_id, position)
                DEFERRABLE INITIALLY DEFERRED
        )
    """)
    op.execute("""
        COMMENT ON COLUMN kb.chunks.id IS
        'Hash of the document ID, the heading and the text. Never update the text of a row.'
    """)


def downgrade() -> None:
    op.execute("DROP TABLE kb.chunks, kb.documents")
    op.execute("DROP SCHEMA kb")
