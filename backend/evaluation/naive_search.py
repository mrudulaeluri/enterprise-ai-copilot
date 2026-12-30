"""The search of the naive baseline, which ignores who is asking.

WARNING: it connects as the admin user and has no permission filter. It is in the evaluation
folder, because that folder is not installed and not part of any image. The search with
permissions is copilot.search.
"""

from psycopg import Connection
from psycopg.rows import class_row

from copilot.embeddings import Embedder
from copilot.search import SearchResult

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


def search_everything(
    connection: Connection, embedder: Embedder, question: str, k: int = 5
) -> list[SearchResult]:
    """The k closest chunks, the closest first. Compares the question with every chunk."""
    if k < 1:
        raise ValueError("k must be at least 1")
    vector = embedder.embed_question(question)
    with connection.cursor(row_factory=class_row(SearchResult)) as cursor:
        values = {"question": str(vector), "model": embedder.model, "k": k}
        return cursor.execute(_SEARCH, values).fetchall()
