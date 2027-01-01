"""Find the chunks that are closest in meaning to a question, for one role.

Run with: python -m copilot.search <role> "<question>" [number of results]

Two independent locks keep restricted text out. The query below only looks at labels that the
role may read, and row-level security in the database hides everything else from copilot_app.
Both also leave out a live source whose access was not checked in the last 15 minutes.
docs/permissions.md explains both.
"""

import asyncio
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import cache

from psycopg.rows import class_row

from copilot.config import Settings
from copilot.database import DatabasePool, create_pool
from copilot.embeddings import E5Embedder, Embedder
from copilot.permissions import Permissions, UnknownRoleError, load_permissions

# Lock 2 reads this setting. "true" limits it to the current transaction, so the next user of
# the connection starts without a role.
_SET_ROLE = "SELECT set_config('copilot.role', %s, true)"

# Lock 1. It is part of the query, so the limit counts only chunks that the role may read.
_MAY_READ = "c.label IN (SELECT r.label FROM kb.label_readers r WHERE r.role = %(role)s)"

# The other part of lock 1. If the sync has stopped, somebody may have lost access since then. The
# export is a fixed copy and no live source. No time means: not checked. A time in the future means
# the same, except for 10 seconds, because a clock can be set back a little.
_WAS_CHECKED = """(c.source = 'export' OR c.source IN (
        SELECT s.source FROM kb.source_checks s
        WHERE s.checked_at BETWEEN statement_timestamp() - interval '15 minutes'
                               AND statement_timestamp() + interval '10 seconds'))"""

# This looks at the times alone and never at rows, so it says nothing about what was left out.
_LEFT_OUT = """
    SELECT s.source FROM kb.source_checks s
    WHERE (s.checked_at BETWEEN statement_timestamp() - interval '15 minutes'
                            AND statement_timestamp() + interval '10 seconds') IS NOT TRUE
    ORDER BY s.source
"""

# <=> is the cosine distance. The chunk ID puts equally close chunks in a fixed order.
_SEARCH = f"""
    SELECT c.id AS chunk_id, c.document_id, d.kind, d.title, d.container, d.authors, d.status,
           d.updated_at, c.heading, c.text, c.message_timestamps,
           1 - (c.embedding <=> %(question)s::vector) AS similarity
    FROM kb.chunks c
    JOIN kb.documents d ON d.external_id = c.document_id
    WHERE c.embedding_model = %(model)s
      AND {_MAY_READ}
      AND {_WAS_CHECKED}
    ORDER BY c.embedding <=> %(question)s::vector, c.id
    LIMIT %(k)s
"""  # noqa: S608

# For a search in one kind of source. It is part of the query too, so the limit counts only these.
_OF_THESE_KINDS = "AND d.kind = ANY(%(kinds)s)\n    ORDER BY c.embedding"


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


class SearchResults(list[SearchResult]):
    """The results, and the live sources that were left out because nobody checked them lately.

    left_out names the same sources to every role. It does not say whether anything was missed.
    """

    def __init__(self, results: Iterable[SearchResult] = (), left_out: Iterable[str] = ()) -> None:
        super().__init__(results)
        self.left_out = tuple(left_out)


async def search(
    pool: DatabasePool,
    embedder: Embedder,
    question: str,
    *,
    role: str,
    k: int = 5,
    kinds: Sequence[str] | None = None,
) -> SearchResults:
    """The k closest chunks that the role may read, the closest first.

    kinds limits the search to some kinds of documents, see kb.documents. Without it, the query is
    the same as if this did not exist.

    The caller must know the role from a trusted place, never from the text of the question.
    An unknown role raises UnknownRoleError before any query runs.
    """
    if k < 1:
        raise ValueError("k must be at least 1")
    _permissions().require_role(role)
    vector = await asyncio.to_thread(embedder.embed_question, question)
    values: dict[str, object] = {
        "question": str(vector),
        "model": embedder.model,
        "role": role,
        "k": k,
    }
    query = _SEARCH
    if kinds is not None:
        query = query.replace("ORDER BY c.embedding", _OF_THESE_KINDS, 1)
        values["kinds"] = list(kinds)
    async with pool.connection() as connection, connection.transaction():
        # Both queries see the same state, so no source can be missing without being named.
        await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        await connection.execute(_SET_ROLE, (role,))
        async with connection.cursor(row_factory=class_row(SearchResult)) as cursor:
            await cursor.execute(query.encode(), values)
            results = await cursor.fetchall()
        left_out = await (await connection.execute(_LEFT_OUT)).fetchall()
    return SearchResults(results, [source for (source,) in left_out])


@cache
def _permissions() -> Permissions:
    return load_permissions()


async def _search_once(role: str, question: str, k: int) -> SearchResults:
    async with create_pool(Settings()) as pool:
        return await search(pool, E5Embedder(), question, role=role, k=k)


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
    if results.left_out:
        print(f"Left out, because not checked lately: {', '.join(results.left_out)}\n")
    for rank, result in enumerate(results, 1):
        note = " (superseded)" if result.status == "superseded" else ""
        print(f"{rank}. {result.similarity:.3f}  {result.title}{note} | {result.heading}")
        print(f"   {result.kind} in {result.container}, by {', '.join(result.authors)}")
        print("   " + " ".join(result.text.split()) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
