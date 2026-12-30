"""Find the chunks that are closest in meaning to a question, for one role.

Run with: python -m copilot.search <role> "<question>" [number of results]

Two independent locks keep restricted text out. The query below only looks at labels that the
role may read, and row-level security in the database hides everything else from copilot_app.
docs/permissions.md explains both.
"""

import asyncio
import sys
from dataclasses import dataclass
from datetime import datetime
from functools import cache

from psycopg.rows import class_row

from copilot.config import Settings
from copilot.database import DatabasePool, create_pool
from copilot.embeddings import Embedder, MiniLmEmbedder
from copilot.permissions import Permissions, UnknownRoleError, load_permissions

# Lock 2 reads this setting. "true" limits it to the current transaction, so the next user of
# the connection starts without a role.
_SET_ROLE = "SELECT set_config('copilot.role', %s, true)"

# Lock 1. It is part of the query, so the limit counts only chunks that the role may read.
_MAY_READ = "c.label IN (SELECT r.label FROM kb.label_readers r WHERE r.role = %(role)s)"

# <=> is the cosine distance. The chunk ID puts equally close chunks in a fixed order.
_SEARCH = f"""
    SELECT c.id AS chunk_id, c.document_id, d.kind, d.title, d.container, d.authors, d.status,
           d.updated_at, c.heading, c.text, c.message_timestamps,
           1 - (c.embedding <=> %(question)s::vector) AS similarity
    FROM kb.chunks c
    JOIN kb.documents d ON d.external_id = c.document_id
    WHERE c.embedding_model = %(model)s
      AND {_MAY_READ}
    ORDER BY c.embedding <=> %(question)s::vector, c.id
    LIMIT %(k)s
"""  # noqa: S608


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


async def search(
    pool: DatabasePool, embedder: Embedder, question: str, *, role: str, k: int = 5
) -> list[SearchResult]:
    """The k closest chunks that the role may read, the closest first.

    The caller must know the role from a trusted place, never from the text of the question.
    An unknown role raises UnknownRoleError before any query runs.
    """
    if k < 1:
        raise ValueError("k must be at least 1")
    _permissions().require_role(role)
    [vector] = await asyncio.to_thread(embedder.embed, [question])
    values = {"question": str(vector), "model": embedder.model, "role": role, "k": k}
    async with pool.connection() as connection, connection.transaction():
        await connection.execute(_SET_ROLE, (role,))
        async with connection.cursor(row_factory=class_row(SearchResult)) as cursor:
            await cursor.execute(_SEARCH, values)
            return await cursor.fetchall()


@cache
def _permissions() -> Permissions:
    return load_permissions()


async def _search_once(role: str, question: str, k: int) -> list[SearchResult]:
    async with create_pool(Settings()) as pool:
        return await search(pool, MiniLmEmbedder(), question, role=role, k=k)


def main() -> int:
    if len(sys.argv) not in (3, 4):
        print('usage: python -m copilot.search <role> "<question>" [number of results]')
        return 2
    k = int(sys.argv[3]) if len(sys.argv) == 4 else 5
    try:
        results = asyncio.run(_search_once(sys.argv[1], sys.argv[2], k))
    except UnknownRoleError as error:
        print(error)
        return 2
    for rank, result in enumerate(results, 1):
        note = " (superseded)" if result.status == "superseded" else ""
        print(f"{rank}. {result.similarity:.3f}  {result.title}{note} | {result.heading}")
        print(f"   {result.kind} in {result.container}, by {', '.join(result.authors)}")
        print("   " + " ".join(result.text.split()) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
