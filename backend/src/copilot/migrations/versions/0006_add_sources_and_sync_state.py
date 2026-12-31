"""Record which source each row came from, and give the sync a place for its state.

The rows that exist all came from the exported files. Nothing about them changes, so their
embeddings stay.
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE kb.documents
            ADD COLUMN source text NOT NULL DEFAULT 'export' CHECK (source <> '')
    """)
    # From now on every writer has to say it.
    op.execute("ALTER TABLE kb.documents ALTER COLUMN source DROP DEFAULT")
    op.execute("CREATE INDEX documents_source ON kb.documents (source)")

    # copilot_app gets no access to this schema.
    op.execute("CREATE SCHEMA sync")
    op.execute("REVOKE ALL ON SCHEMA sync FROM PUBLIC")
    op.execute("""
        CREATE TABLE sync.positions (
            source   text PRIMARY KEY,
            position text NOT NULL CHECK (position <> ''),
            saved_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        COMMENT ON COLUMN sync.positions.position IS
        'Every change before this one is stored. Saved only after the changes themselves.'
    """)
    op.execute("""
        CREATE TABLE sync.files (
            external_id text PRIMARY KEY
                        REFERENCES kb.documents (external_id) ON DELETE CASCADE,
            version     bigint NOT NULL,
            made_with   text NOT NULL
        )
    """)
    op.execute("""
        COMMENT ON COLUMN sync.files.made_with IS
        'The model and the rules that turned the file into rows. New ones need the text again.'
    """)
    op.execute("""
        CREATE TABLE sync.events (
            id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            source      text NOT NULL,
            external_id text NOT NULL,
            action      text NOT NULL CHECK (action IN (
                            'added', 'edited', 'details', 'relabeled', 'withheld', 'removed')),
            old_label   text,
            new_label   text,
            happened_at timestamptz,
            noticed_at  timestamptz NOT NULL,
            done_at     timestamptz NOT NULL
        )
    """)
    op.execute("""
        COMMENT ON TABLE sync.events IS
        'When each change happened, was noticed and took effect. Never add a title or a text.'
    """)
    op.execute("""
        COMMENT ON COLUMN sync.events.happened_at IS
        'As the source says. NULL if only the complete comparison found the change.'
    """)


def downgrade() -> None:
    op.execute("DROP TABLE sync.events, sync.files, sync.positions")
    op.execute("DROP SCHEMA sync")
    op.execute("ALTER TABLE kb.documents DROP COLUMN source")
