"""Find the chunks that are closest in meaning to a question.

Run with: python -m copilot.search "<question>" [number of results]

The search does not look at who is asking. Until it does, only the admin user can read
the index, and nothing in the API may call this.
"""

import sys
from dataclasses import dataclass
from datetime import datetime

from psycopg import Connection
from psycopg.rows import class_row

from copilot.config import MigrationSettings
from copilot.database import connect_as_admin
from copilot.embeddings import Embedder, MiniLmEmbedder

# <=> is the cosine distance. The chunk ID puts equally close chunks in a fixed order.
_SEARCH = """
    SELECT c.id AS chunk_id, c.document_id, d.kind, d.title, d.container, d.authors, d.status,
           d.updated_at, c.heading, c.text, c.message_timestamps,
           1 - (c.embedding <=> %(question)s::vector) AS similarity
    FROM kb.chunks c
    JOIN kb.documents d ON d.external_id = c.document_id
    WHERE c.embedding_model = %(model)s
    ORDER BY c.embedding <=> %(question)s::vector, c.id
    LIMIT %(k)s
"""


@dataclass(frozen=True, slots=True)
class SearchResult:
    chunk_id: str
    document_id: str
    kind: str
    title: str
    container: str
    authors: list[str]
    status: str
    updated_at: datetime
    heading: str
    text: str
    message_timestamps: list[str]
    similarity: float


def search(
    connection: Connection, embedder: Embedder, question: str, k: int = 5
) -> list[SearchResult]:
    """The k closest chunks, the closest first. Compares the question with every chunk."""
    if k < 1:
        raise ValueError("k must be at least 1")
    [vector] = embedder.embed([question])
    with connection.cursor(row_factory=class_row(SearchResult)) as cursor:
        values = {"question": str(vector), "model": embedder.model, "k": k}
        return cursor.execute(_SEARCH, values).fetchall()


def main() -> int:
    if len(sys.argv) not in (2, 3):
        print('usage: python -m copilot.search "<question>" [number of results]')
        return 2
    k = int(sys.argv[2]) if len(sys.argv) == 3 else 5
    with connect_as_admin(MigrationSettings()) as connection:
        results = search(connection, MiniLmEmbedder(), sys.argv[1], k)
    for rank, result in enumerate(results, 1):
        note = " (superseded)" if result.status == "superseded" else ""
        print(f"{rank}. {result.similarity:.3f}  {result.title}{note} | {result.heading}")
        print(f"   {result.kind} in {result.container}, by {', '.join(result.authors)}")
        print("   " + " ".join(result.text.split()) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
