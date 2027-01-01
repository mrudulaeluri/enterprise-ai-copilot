"""Bring the search index up to date with a folder of exported files.

Run with: python -m copilot.ingest <folder>

It only works on what changed since the last run, and all changes happen in one
transaction, so a search never sees half of them. It connects as the admin user, because
copilot_app may only read.

A source whose access label is missing or unknown is never stored, and an earlier version of
it is removed.

Every row knows its source. Bringing one source up to date never touches the rows of another.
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
from copilot.embeddings import E5Embedder, Embedder
from copilot.exported_files import ExportedFiles
from copilot.permissions import load_permissions
from copilot.sources import Source, SourceDocument

logger = logging.getLogger(__name__)

_LOCK = 7_310_300  # any number that no other job uses

EXPORT = "export"  # The name of the exported files as a source.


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
    label: str
    source: SourceDocument | Conversation

    def content_hash(self, embedder: Embedder) -> str:
        """Changes with anything that would change the stored rows, except for the label.

        The label is compared on its own, because a new one needs no new embeddings.
        """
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


@dataclass(frozen=True, slots=True)
class Refused:
    """A document or a conversation that nobody can find, because its label is unusable."""

    external_id: str
    # The document or the channel whose label has to be corrected.
    source_id: str
    problem: str


@dataclass(slots=True)
class Changes:
    """How the source differs from the index."""

    added: list[Entry] = field(default_factory=list)
    edited: list[Entry] = field(default_factory=list)
    relabeled: list[Entry] = field(default_factory=list)  # Nothing but the label is new.
    removed: list[str] = field(default_factory=list)
    refused: list[Refused] = field(default_factory=list)
    skipped: int = 0

    @property
    def is_empty(self) -> bool:
        """Whether the index is up to date. Refused sources are not part of it."""
        return not (self.added or self.edited or self.relabeled or self.removed)


@dataclass(frozen=True, slots=True)
class Report:
    changes: Changes
    chunks_added: int
    chunks_removed: int
    too_long: int


def read_entries(source: Source) -> tuple[list[Entry], list[Refused]]:
    """Every document, and every Slack thread or day as one more document.

    Those without a known label come back separately.
    """
    known = load_permissions().labels
    entries: list[Entry] = []
    refused: list[Refused] = []
    for document in source.documents():
        name = document.external_id
        label = document.label
        if label is None or label not in known:
            refused.append(Refused(name, f"document {name}", _describe({label})))
            continue
        entries.append(document_entry(document, label))
    for conversation in group_messages(source.messages()):
        messages = conversation.messages
        labels = {message.label for message in messages}
        label = messages[0].label
        if label is None or label not in known or len(labels) > 1:
            channel = f"channel {messages[0].channel_id}"
            refused.append(Refused(conversation.external_id, channel, _describe(labels)))
            continue
        entries.append(conversation_entry(conversation, label))
    names = Counter([e.external_id for e in entries] + [r.external_id for r in refused])
    repeated = [name for name, n in names.items() if n > 1]
    if repeated:
        raise IngestError(f"used more than once: {', '.join(sorted(repeated)[:5])}")
    return entries, refused


def document_entry(document: SourceDocument, label: str) -> Entry:
    return Entry(
        external_id=document.external_id,
        kind="document",
        title=document.title,
        container=document.container,
        authors=(document.author,),
        created_at=document.created_at,
        updated_at=document.updated_at,
        status=document.status,
        label=label,
        source=document,
    )


def conversation_entry(conversation: Conversation, label: str) -> Entry:
    messages = conversation.messages
    return Entry(
        external_id=conversation.external_id,
        kind="thread" if conversation.is_thread else "channel_day",
        title=messages[0].title,
        container=messages[0].container,
        authors=tuple(dict.fromkeys(message.author for message in messages)),
        created_at=messages[0].created_at,
        updated_at=max(message.updated_at for message in messages),
        status="active",
        label=label,
        source=conversation,
    )


def _describe(labels: set[str | None]) -> str:
    if len(labels) > 1:
        return "has more than one label"
    [label] = labels
    return "has no label" if label is None else f"has the unknown label {label!r}"


def find_changes(
    connection: Connection, source: Source, embedder: Embedder, source_name: str = EXPORT
) -> Changes:
    entries, refused = read_entries(source)
    if not entries and not refused:
        # More likely a wrong folder than a company that deleted everything.
        raise IngestError("the source is empty")
    rows = connection.execute(
        "SELECT external_id, content_hash, label FROM kb.documents WHERE source = %s",
        (source_name,),
    )
    stored = {name: (content_hash, label) for name, content_hash, label in rows}
    # Whatever is refused counts as gone, so an earlier version of it is removed.
    removed = sorted(stored.keys() - {entry.external_id for entry in entries})
    changes = Changes(removed=removed, refused=refused)
    for entry in entries:
        content_hash, label = stored.get(entry.external_id, (None, None))
        if content_hash is None:
            changes.added.append(entry)
        elif content_hash != entry.content_hash(embedder):
            changes.edited.append(entry)
        elif label != entry.label:
            changes.relabeled.append(entry)
        else:
            changes.skipped += 1
    return changes


def ingest(
    connection: Connection, source: Source, embedder: Embedder, source_name: str = EXPORT
) -> Report:
    """Add, replace and remove whatever differs from the source, in one transaction."""
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))
        changes = find_changes(connection, source, embedder, source_name)
        before = _chunk_ids(connection)

        # The foreign key deletes the chunks along with their document.
        connection.execute(
            "DELETE FROM kb.documents WHERE external_id = ANY(%s) AND source = %s",
            (changes.removed, source_name),
        )
        for entry in changes.relabeled:
            # The foreign key passes the label on to the chunks.
            connection.execute(
                "UPDATE kb.documents SET label = %s WHERE external_id = %s",
                (entry.label, entry.external_id),
            )
        too_long = store_entries(connection, changes.added + changes.edited, embedder, source_name)

        after = _chunk_ids(connection)
    return Report(changes, len(after - before), len(before - after), too_long)


def _chunk_ids(connection: Connection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT id FROM kb.chunks")}


def store_entries(
    connection: Connection, entries: list[Entry], embedder: Embedder, source_name: str
) -> int:
    """Add or replace documents with their chunks. Returns how many chunks are too long.

    The caller opens the transaction.
    """
    new_chunks: list[tuple[Entry, int, Chunk]] = []
    for entry in entries:
        new_chunks += _store_entry(connection, entry, embedder, source_name)
    return _store_chunks(connection, new_chunks, embedder)


def _store_entry(
    connection: Connection, entry: Entry, embedder: Embedder, source_name: str
) -> list[tuple[Entry, int, Chunk]]:
    """Write the document, drop its outdated chunks and return the ones that are missing."""
    old = connection.execute(
        "SELECT title FROM kb.documents WHERE external_id = %s", (entry.external_id,)
    ).fetchone()
    written = connection.execute(
        """
        INSERT INTO kb.documents (external_id, kind, title, container, authors, created_at,
                                  updated_at, status, label, content_hash, source)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (external_id) DO UPDATE SET
            kind = EXCLUDED.kind, title = EXCLUDED.title, container = EXCLUDED.container,
            authors = EXCLUDED.authors, created_at = EXCLUDED.created_at,
            updated_at = EXCLUDED.updated_at, status = EXCLUDED.status,
            label = EXCLUDED.label, content_hash = EXCLUDED.content_hash
        WHERE kb.documents.source = EXCLUDED.source
        """,
        (
            *(entry.external_id, entry.kind, entry.title, entry.container, list(entry.authors)),
            *(entry.created_at, entry.updated_at, entry.status),
            *(entry.label, entry.content_hash(embedder), source_name),
        ),
    ).rowcount
    if written != 1:
        raise IngestError(f"{entry.external_id} already belongs to another source")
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
    """Embed and insert the chunks. Returns how many are longer than they should be."""
    texts = [embedding_text(entry.title, chunk.heading, chunk.text) for entry, _, chunk in chunks]
    too_long = 0
    with connection.cursor() as cursor:
        for (entry, position, chunk), text, vector in zip(
            chunks, texts, embedder.embed(texts), strict=True
        ):
            tokens = embedder.count_tokens(text)
            if tokens > embedder.max_tokens:
                too_long += 1
                # Without the title or the heading, because both may be secret.
                logger.warning("%s: chunk %d is too long", entry.external_id, position + 1)
            cursor.execute(
                """
                INSERT INTO kb.chunks (id, document_id, label, source, position, heading, text,
                                       message_timestamps, token_count, embedding_model, embedding)
                SELECT %s, external_id, label, source, %s, %s, %s, %s, %s, %s, %s::vector
                FROM kb.documents WHERE external_id = %s
                """,
                (
                    *(chunk.id, position, chunk.heading, chunk.text),
                    *(list(chunk.message_timestamps), tokens, embedder.model, str(vector)),
                    entry.external_id,
                ),
            )
    return too_long


def refusals(refused: list[Refused]) -> list[str]:
    """One line per document or channel, and a total. Titles stay out, they may be secret."""
    counts = Counter((item.source_id, item.problem) for item in refused)
    lines = [
        f"NOT SEARCHABLE: {source_id} {problem} ({n} left out)"
        for (source_id, problem), n in counts.items()
    ]
    if refused:
        lines.append(f"{len(refused)} documents and conversations are not searchable")
    return lines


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
        report = ingest(connection, ExportedFiles(Path(sys.argv[1])), E5Embedder())
    changes = report.changes
    logger.info(
        "%d added, %d edited, %d with only a new label, %d removed, %d unchanged and skipped",
        *(len(changes.added), len(changes.edited), len(changes.relabeled)),
        *(len(changes.removed), changes.skipped),
    )
    for line in refusals(changes.refused):
        logger.warning(line)
    logger.info(
        "%d chunks added, %d chunks removed, %d longer than a chunk should be, %.1f seconds",
        *(report.chunks_added, report.chunks_removed, report.too_long),
        time.perf_counter() - started,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
