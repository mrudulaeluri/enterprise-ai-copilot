"""Integration tests for ingest and search. Start the local stack with "make up" first.

The tests that change the index use a fake model, and roll everything back at the end.
"""

import re
import secrets
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from fakes import FakeEmbedder, FakeSource, document, message
from psycopg import Connection, sql

from copilot.config import MigrationSettings
from copilot.database import connect_as_admin
from copilot.embeddings import MODEL, REVISION
from copilot.exported_files import ExportedFiles
from copilot.ingest import find_changes, ingest
from copilot.permissions import load_permissions
from evaluation.naive_search import search_everything
from evaluation.own_index import own_index
from larkfield.export import export
from larkfield.load import Larkfield

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parents[2]
TABLES = ["documents", "chunks"]
COLUMNS = {
    "documents": "external_id kind title container authors created_at updated_at status "
    "content_hash label source",
    "chunks": "id document_id position heading text message_timestamps token_count "
    "embedding_model embedding label source",
}
GATE = "## Gate\n\nStop at the gate and show your badge.\n\n"
DOCKS = "## Docks\n\nBack in slowly.\n\n"


class RealSettings(FakeEmbedder):
    """The name and the limit of the real model, to compare hashes without loading it."""

    def __init__(self) -> None:
        super().__init__(max_tokens=256, model=f"{MODEL}@{REVISION}")


@pytest.fixture
def admin() -> Iterator[Connection]:
    with connect_as_admin(MigrationSettings()) as connection:
        yield connection


@pytest.fixture
def scratch(admin: Connection) -> Iterator[Connection]:
    """An empty index inside a transaction that is never committed."""
    with admin.transaction(force_rollback=True):
        admin.execute("DELETE FROM kb.documents")
        yield admin


def chunks_in(connection: Connection) -> dict[str, str]:
    return dict(connection.execute("SELECT id, heading FROM kb.chunks").fetchall())


# What the stack has stored


def test_index_matches_the_current_content(
    admin: Connection, larkfield: Larkfield, tmp_path: Path
) -> None:
    export(larkfield, tmp_path, for_ingest=True)

    changes = find_changes(admin, ExportedFiles(tmp_path), RealSettings())

    assert changes.is_empty
    kinds: dict[str, int] = dict(
        admin.execute("SELECT kind, count(*) FROM kb.documents GROUP BY kind").fetchall()
    )
    assert kinds["document"] == len(larkfield.content.documents)
    timestamps = admin.execute("SELECT unnest(message_timestamps) FROM kb.chunks").fetchall()
    assert sorted(ts for (ts,) in timestamps) == sorted(m.ts for m in larkfield.content.messages)


def answer_key_in(connection: Connection, larkfield: Larkfield) -> list[str]:
    """Every fact ID or own document ID in the kb schema, and labels outside of their column."""
    ids = {fact.id for fact in larkfield.data.facts}
    ids |= {document.id for document in larkfield.content.documents}
    labels = {document.label for document in larkfield.content.documents}
    found = []
    for table in TABLES:
        rows = connection.execute(
            sql.SQL("SELECT to_jsonb(t) - 'embedding' - 'label' FROM {} t").format(
                sql.Identifier("kb", table)
            )
        ).fetchall()
        for (row,) in rows:
            text = " ".join(str(value) for value in row.values())
            found += sorted(ids & set(re.findall(r"\b(?:DOC-)?[A-Z]{3}-\d{3}\b", text)))
            found += [f"{table}.{name}" for name, value in row.items() if str(value) in labels]
    return found


def test_no_part_of_the_answer_key_is_stored(admin: Connection, larkfield: Larkfield) -> None:
    for table, names in COLUMNS.items():
        rows = admin.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'kb' AND table_name = %s ORDER BY ordinal_position",
            (table,),
        ).fetchall()
        assert [name for (name,) in rows] == names.split()
    assert answer_key_in(admin, larkfield) == []


@pytest.mark.parametrize(
    ("text", "title", "found"),
    [
        ("See PEO-040.", "Notes", ["PEO-040"]),
        ("Fine.", "Copy of DOC-PEO-001", ["DOC-PEO-001"]),
        ("Fine.", "people", ["documents.title"]),
    ],
)
def test_answer_key_would_be_noticed(
    scratch: Connection, larkfield: Larkfield, text: str, title: str, found: list[str]
) -> None:
    ingest(scratch, FakeSource([document("d1", text, title)]), FakeEmbedder())

    assert answer_key_in(scratch, larkfield) == found


def test_search_is_exact(admin: Connection) -> None:
    """An index on the embedding could make the search approximate."""
    rows = admin.execute(
        "SELECT indexdef FROM pg_indexes WHERE schemaname = 'kb' AND indexdef ~ 'embedding'"
    ).fetchall()

    assert rows == []


def test_model_works_without_network_access() -> None:
    images = _run("docker", "compose", "config", "--images", "ingest").split()
    [image] = [name for name in images if name.endswith("ingest")]
    code = (
        "from copilot.embeddings import E5Embedder as M; m = M();"
        "a, b, c = m.embed(['a truck', 'a lorry', 'a salary']);"
        "dot = lambda x, y: sum(i * j for i, j in zip(x, y));"
        "print(len(a), dot(a, b) > dot(a, c))"
    )

    output = _run("docker", "run", "--rm", "--network", "none", image, "python", "-c", code)

    assert output.split() == ["768", "True"]


def _run(*command: str) -> str:
    return subprocess.run(  # noqa: S603
        command, cwd=ROOT, check=True, capture_output=True, text=True, timeout=300
    ).stdout


def test_baseline_gets_the_same_texts_in_a_database_of_its_own(
    admin: Connection, larkfield: Larkfield
) -> None:
    """With the size of the vectors that its model has. The model itself is a fake here."""
    name = f"baseline_test_{secrets.token_hex(4)}"
    embedder = FakeEmbedder(max_tokens=256, dimension=384)
    documents = "SELECT external_id, label FROM kb.documents ORDER BY external_id"
    before = chunks_in(admin)
    try:
        for _ in range(2):  # The second time nothing is left to do.
            embedder.embedded.clear()
            settings = own_index(name, 384, embedder, larkfield, load_permissions())
        assert embedder.embedded == []
        with connect_as_admin(settings) as connection:
            stored = connection.execute(documents).fetchall()
            assert stored == admin.execute(documents).fetchall() != []
            size = connection.execute("SELECT DISTINCT vector_dims(embedding) FROM kb.chunks")
            assert size.fetchall() == [(384,)]
        assert chunks_in(admin) == before
    finally:
        admin.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
        )


# Incremental ingest


def test_second_ingest_changes_nothing(scratch: Connection) -> None:
    source = FakeSource([document("d1", GATE + DOCKS)], [message(0, "Hello")])
    ingest(scratch, source, FakeEmbedder())
    before = scratch.execute("SELECT id, xmin::text FROM kb.chunks").fetchall()
    embedder = FakeEmbedder()

    report = ingest(scratch, source, embedder)

    assert report.changes.skipped == 2 and report.changes.is_empty
    assert embedder.embedded == []
    assert scratch.execute("SELECT id, xmin::text FROM kb.chunks").fetchall() == before


def test_edited_section_replaces_only_its_own_chunk(scratch: Connection) -> None:
    ingest(scratch, FakeSource([document("d1", GATE + DOCKS)]), FakeEmbedder())
    before = chunks_in(scratch)
    embedder = FakeEmbedder()

    text = "## New\n\nHi.\n\n" + GATE + DOCKS.replace("slowly", "quickly")
    report = ingest(scratch, FakeSource([document("d1", text)]), embedder)

    after = chunks_in(scratch)
    assert [after[key] for key in before.keys() & after.keys()] == ["Gate"]
    assert (report.chunks_added, report.chunks_removed) == (2, 1)
    assert len(embedder.embedded) == 2
    rows = scratch.execute("SELECT heading FROM kb.chunks ORDER BY position").fetchall()
    assert rows == [("New",), ("Gate",), ("Docks",)]


@pytest.mark.parametrize(
    ("title", "model"), [("Another title", "fake@1"), ("Yard rules", "fake@2")]
)
def test_new_title_or_model_embeds_everything_again(
    scratch: Connection, title: str, model: str
) -> None:
    ingest(scratch, FakeSource([document("d1", GATE + DOCKS)]), FakeEmbedder())
    before = chunks_in(scratch)
    embedder = FakeEmbedder(model=model)

    ingest(scratch, FakeSource([document("d1", GATE + DOCKS, title)]), embedder)

    assert chunks_in(scratch) == before
    assert len(embedder.embedded) == 2
    assert scratch.execute("SELECT DISTINCT embedding_model FROM kb.chunks").fetchall() == [
        (model,)
    ]


def test_missing_document_is_removed_with_its_chunks(scratch: Connection) -> None:
    both = [document("d1", GATE), document("d2", DOCKS)]
    ingest(scratch, FakeSource(both), FakeEmbedder())

    report = ingest(scratch, FakeSource(both[1:]), FakeEmbedder())

    assert report.changes.removed == ["d1"]
    assert list(chunks_in(scratch).values()) == ["Docks"]
    results = search_everything(scratch, FakeEmbedder(), "show your badge at the gate", 10)
    assert [result.document_id for result in results] == ["d2"]


def test_failed_ingest_changes_nothing(scratch: Connection) -> None:
    class BrokenEmbedder(FakeEmbedder):
        def embed(self, texts: object) -> list[list[float]]:
            raise RuntimeError("out of memory")

    ingest(scratch, FakeSource([document("d1", GATE)]), FakeEmbedder())
    before = chunks_in(scratch)

    with pytest.raises(RuntimeError, match="out of memory"):
        ingest(scratch, FakeSource([document("d2", DOCKS)]), BrokenEmbedder())

    assert chunks_in(scratch) == before


# Search


def test_search_returns_the_closest_chunks_first(scratch: Connection) -> None:
    source = FakeSource(
        [document("d1", GATE + DOCKS)],
        [message(0, "Where is the gate?", thread=0), message(1, "Behind the badge office", 0)],
    )
    ingest(scratch, source, FakeEmbedder())

    results = search_everything(scratch, FakeEmbedder(), "Stop at the gate and show your badge", 2)
    everything = search_everything(scratch, FakeEmbedder(), "gate", 10)

    assert [result.heading for result in results] == ["Gate", "March 2, 2026"]
    assert results[0].similarity > results[1].similarity
    assert results[1].message_timestamps == [m.ts for m in source.chat]
    assert len(everything) == 3
    similarities = [result.similarity for result in everything]
    assert similarities == sorted(similarities, reverse=True)
