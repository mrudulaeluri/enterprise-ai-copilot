"""Bring the search index up to date with a folder of exported files.

Run with: python -m copilot.ingest <folder>

It only works on what changed since the last run, and all changes happen in one
transaction, so a search never sees half of them. It connects as the admin user, because
copilot_app has no access to the index yet.
"""

import hashlib
import json
import logging
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from psycopg import Connection

from copilot.chunking import (
    CHUNKING_VERSION,
    Chunk,
    Conversation,
    chunk_conversation,
    chunk_document,
    embedding_text,
    group_messages,
)
from copilot.config import MigrationSettings
from copilot.database import connect_as_admin
from copilot.embeddings import Embedder, MiniLmEmbedder
from copilot.exported_files import ExportedFiles
from copilot.sources import Source, SourceDocument

logger = logging.getLogger(__name__)

_LOCK = 7_310_300  # any number that no other job uses


class IngestError(ValueError):
    """The source cannot be right, so the index is left as it is."""


@dataclass(frozen=True, slots=True)
class Entry:
    """One row of kb.documents, and the source it is made from."""

    external_id: str
    kind: str
    title: str
    container: str
    authors: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    status: str
    source: SourceDocument | Conversation

    def content_hash(self, embedder: Embedder) -> str:
        """Changes with anything that would change the stored rows."""
        texts = (
            [self.source.text]
            if isinstance(self.source, SourceDocument)
            else [[m.ts, m.author, m.text] for m in self.source.messages]
        )
        content = [
            *(self.kind, self.title, self.container, self.authors, self.status, texts),
            *(self.created_at.isoformat(), self.updated_at.isoformat()),
            *(embedder.model, embedder.max_tokens, CHUNKING_VERSION),
        ]
        return hashlib.sha256(json.dumps(content, ensure_ascii=False).encode()).hexdigest()

    def chunks(self, embedder: Embedder) -> list[Chunk]:
        if isinstance(self.source, SourceDocument):
            return chunk_document(self.source, embedder.count_tokens, embedder.max_tokens)
        return chunk_conversation(self.source, embedder.count_tokens, embedder.max_tokens)


@dataclass(slots=True)
class Changes:
    """How the source differs from the index."""

    added: list[Entry] = field(default_factory=list)
    edited: list[Entry] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    skipped: int = 0

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.edited or self.removed)


@dataclass(frozen=True, slots=True)
class Report:
    changes: Changes
    chunks_added: int
    chunks_removed: int
    too_long: int


def read_entries(source: Source) -> list[Entry]:
    """Every document, and every Slack thread or day as one more document."""
    entries = [
        Entry(
            external_id=document.external_id,
            kind="document",
            title=document.title,
            container=document.container,
            authors=(document.author,),
            created_at=document.created_at,
            updated_at=document.updated_at,
            status=document.status,
            source=document,
        )
        for document in source.documents()
    ]
    for conversation in group_messages(source.messages()):
        messages = conversation.messages
        entries.append(
            Entry(
                external_id=conversation.external_id,
                kind="thread" if conversation.is_thread else "channel_day",
                title=messages[0].title,
                container=messages[0].container,
                authors=tuple(dict.fromkeys(message.author for message in messages)),
                created_at=messages[0].created_at,
                updated_at=max(message.updated_at for message in messages),
                status="active",
                source=conversation,
            )
        )
    repeated = [name for name, n in Counter(e.external_id for e in entries).items() if n > 1]
    if repeated:
        raise IngestError(f"used more than once: {', '.join(sorted(repeated)[:5])}")
    return entries


def find_changes(connection: Connection, source: Source, embedder: Embedder) -> Changes:
    entries = read_entries(source)
    if not entries:
        # More likely a wrong folder than a company that deleted everything.
        raise IngestError("the source is empty")
    rows = connection.execute("SELECT external_id, content_hash FROM kb.documents").fetchall()
    stored: dict[str, str] = dict(rows)
    changes = Changes(removed=sorted(stored.keys() - {entry.external_id for entry in entries}))
    for entry in entries:
        if entry.external_id not in stored:
            changes.added.append(entry)
        elif stored[entry.external_id] != entry.content_hash(embedder):
            changes.edited.append(entry)
        else:
            changes.skipped += 1
    return changes


def ingest(connection: Connection, source: Source, embedder: Embedder) -> Report:
    """Add, replace and remove whatever differs from the source, in one transaction."""
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))
        changes = find_changes(connection, source, embedder)
        before = _chunk_ids(connection)

        # The foreign key deletes the chunks along with their document.
        connection.execute(
            "DELETE FROM kb.documents WHERE external_id = ANY(%s)", (changes.removed,)
        )
        new_chunks: list[tuple[Entry, int, Chunk]] = []
        for entry in changes.added + changes.edited:
            new_chunks += _store_entry(connection, entry, embedder)
        too_long = _store_chunks(connection, new_chunks, embedder)

        after = _chunk_ids(connection)
    return Report(changes, len(after - before), len(before - after), too_long)


def _chunk_ids(connection: Connection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT id FROM kb.chunks")}


def _store_entry(
    connection: Connection, entry: Entry, embedder: Embedder
) -> list[tuple[Entry, int, Chunk]]:
    """Write the document, drop its outdated chunks and return the ones that are missing."""
    old = connection.execute(
        "SELECT title FROM kb.documents WHERE external_id = %s", (entry.external_id,)
    ).fetchone()
    connection.execute(
        """
        INSERT INTO kb.documents (external_id, kind, title, container, authors, created_at,
                                  updated_at, status, content_hash)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (external_id) DO UPDATE SET
            kind = EXCLUDED.kind, title = EXCLUDED.title, container = EXCLUDED.container,
            authors = EXCLUDED.authors, created_at = EXCLUDED.created_at,
            updated_at = EXCLUDED.updated_at, status = EXCLUDED.status,
            content_hash = EXCLUDED.content_hash
        """,
        (
            *(entry.external_id, entry.kind, entry.title, entry.container, list(entry.authors)),
            *(entry.created_at, entry.updated_at, entry.status, entry.content_hash(embedder)),
        ),
    )
    chunks = entry.chunks(embedder)
    # A chunk that stays keeps its embedding, unless the model or the title in front of the
    # text has changed.
    same_title = old is not None and old[0] == entry.title
    connection.execute(
        """
        DELETE FROM kb.chunks
        WHERE document_id = %s AND NOT (id = ANY(%s) AND embedding_model = %s AND %s)
        """,
        (entry.external_id, [chunk.id for chunk in chunks], embedder.model, same_title),
    )
    kept = {
        row[0]
        for row in connection.execute(
            "SELECT id FROM kb.chunks WHERE document_id = %s", (entry.external_id,)
        )
    }
    missing = []
    for position, chunk in enumerate(chunks):
        if chunk.id in kept:
            connection.execute(
                "UPDATE kb.chunks SET position = %s WHERE id = %s", (position, chunk.id)
            )
        else:
            missing.append((entry, position, chunk))
    return missing


def _store_chunks(
    connection: Connection, chunks: list[tuple[Entry, int, Chunk]], embedder: Embedder
) -> int:
    """Embed and insert the chunks. Returns how many are too long for the model."""
    texts = [embedding_text(entry.title, chunk.heading, chunk.text) for entry, _, chunk in chunks]
    too_long = 0
    with connection.cursor() as cursor:
        for (entry, position, chunk), text, vector in zip(
            chunks, texts, embedder.embed(texts), strict=True
        ):
            tokens = embedder.count_tokens(text)
            if tokens > embedder.max_tokens:
                too_long += 1
                logger.warning("%s: the model ignores the end of %r", entry.title, chunk.heading)
            cursor.execute(
                """
                INSERT INTO kb.chunks (id, document_id, position, heading, text,
                                       message_timestamps, token_count, embedding_model, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::vector)
                """,
                (
                    *(chunk.id, entry.external_id, position, chunk.heading, chunk.text),
                    *(list(chunk.message_timestamps), tokens, embedder.model, str(vector)),
                ),
            )
    return too_long


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python -m copilot.ingest <folder>")
        return 2
    settings = MigrationSettings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    started = time.perf_counter()
    with connect_as_admin(settings) as connection:
        report = ingest(connection, ExportedFiles(Path(sys.argv[1])), MiniLmEmbedder())
    changes = report.changes
    logger.info(
        "%d added, %d edited, %d removed, %d unchanged and skipped",
        *(len(changes.added), len(changes.edited), len(changes.removed), changes.skipped),
    )
    logger.info(
        "%d chunks added, %d chunks removed, %d longer than the model can read, %.1f seconds",
        *(report.chunks_added, report.chunks_removed, report.too_long),
        time.perf_counter() - started,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
