"""Compares search settings on the search questions.

Run with: python -m evaluation.search_lab [setting ...]
The first round, on its side "tune": python -m evaluation.search_lab --side tune [setting ...]
The winner of the first round, once: python -m evaluation.search_lab --check <setting>
Delete its databases with: python -m evaluation.search_lab --drop

Each embedding model gets a database of its own next to the real one, with the same tables,
labels, rules and chunks, so vectors of different models never meet. Every search connects as
copilot_app and has both locks: the filter by role inside each query, before its limit, and
row-level security. The reranker only gets what these queries return.

No score uses statistics over all texts, so a restricted text cannot change the rank of another
one. PostgreSQL's ts_rank looks at one text at a time, and BY_RARE_WORDS counts how rare a word is
only in the chunks that the role may read.
"""

import argparse
import json
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any

import psycopg
from psycopg import Connection, sql
from psycopg.rows import class_row

from copilot.config import APP_ROLE, MigrationSettings
from copilot.database import connect_as_admin
from copilot.exported_files import ExportedFiles
from copilot.ingest import ingest
from copilot.migrate import apply_migrations, bootstrap, copy_label_rules
from copilot.search import SearchResult
from evaluation.questions import QuestionSets, load_question_sets
from evaluation.recall import (
    RESULTS,
    Outcome,
    counted_questions,
    current_commit,
    describe_set,
    measure,
    percentiles,
)
from larkfield.export import export

if TYPE_CHECKING:
    from sentence_transformers import CrossEncoder, SentenceTransformer

_DATABASE = "search_lab_"
CHUNK_TOKENS = 256  # The same for every model, so that all of them search the same chunks.
_FUSION = 60  # The usual constant of reciprocal rank fusion.
_PER_LIST = 50  # How many results of each list take part in the fusion.


@dataclass(frozen=True)
class Model:
    """An embedding model. The prefixes are those of its model card."""

    key: str
    name: str
    revision: str
    dimension: int
    question_prefix: str = ""
    passage_prefix: str = ""

    max_tokens = CHUNK_TOKENS

    @property
    def model(self) -> str:
        return f"{self.name}@{self.revision}"

    @cached_property
    def _transformer(self) -> "SentenceTransformer":
        from sentence_transformers import SentenceTransformer

        return SentenceTransformer(
            self.name,
            revision=self.revision,
            device="cpu",
            trust_remote_code=False,
            # Half precision, in which some models are stored, is very slow on a CPU.
            model_kwargs={"use_safetensors": True, "dtype": "float32"},
        )

    def count_tokens(self, text: str) -> int:
        """Counted by the current model for every model, so that the chunks stay the same."""
        tokenizer = MINILM._transformer.tokenizer
        return len(tokenizer.encode(text, truncation=False, verbose=False))

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return self._embed([self.passage_prefix + text for text in texts])

    def embed_question(self, question: str) -> list[float]:
        return self._embed([self.question_prefix + question])[0]

    def _embed(self, texts: list[str]) -> list[list[float]]:
        vectors = self._transformer.encode(texts, batch_size=64, show_progress_bar=False, prompt="")
        return [[float(value) for value in vector] for vector in vectors]


@dataclass(frozen=True)
class Reranker:
    """A model that reads the question together with one text and gives a score."""

    name: str
    revision: str

    @cached_property
    def _model(self) -> "CrossEncoder":
        from sentence_transformers import CrossEncoder

        return CrossEncoder(
            self.name,
            revision=self.revision,
            device="cpu",
            max_length=512,
            trust_remote_code=False,
            # Half precision, in which one of the models is stored, is very slow on a CPU.
            model_kwargs={"use_safetensors": True, "dtype": "float32"},
        )

    def order(self, question: str, results: Sequence[SearchResult]) -> list[SearchResult]:
        if not results:
            return []
        pairs = [(question, f"{r.title}\n{r.heading}\n{r.text}") for r in results]
        # Sorted by length, so that in small batches one long thread slows down only a few.
        scores = self._model.predict(pairs, batch_size=4, show_progress_bar=False)
        ranked = sorted(zip(scores, results, strict=True), key=lambda x: (-x[0], x[1].chunk_id))
        return [result for _, result in ranked]


MINILM = Model(
    "minilm",
    "sentence-transformers/all-MiniLM-L6-v2",
    "1110a243fdf4706b3f48f1d95db1a4f5529b4d41",
    384,
)
_FOR_SEARCH = "Represent this sentence for searching relevant passages: "
BGE = Model(
    "bge",
    "BAAI/bge-small-en-v1.5",
    "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a",
    384,
    question_prefix=_FOR_SEARCH,
)
E5 = Model(
    "e5",
    "intfloat/e5-small-v2",
    "ffb93f3bd4047442299a41ebb6fa998a38507c52",
    384,
    question_prefix="query: ",
    passage_prefix="passage: ",
)
ARCTIC = Model(
    "arctic",
    "Snowflake/snowflake-arctic-embed-m-v1.5",
    "e58a8f756156a1293d763f17e3aae643474e9b8a",
    768,
    question_prefix=_FOR_SEARCH,
)
E5_BASE = Model(
    "e5_base",
    "intfloat/e5-base-v2",
    "f52bf8ec8c7124536f0efb74aca902b2995e5bcd",
    768,
    question_prefix="query: ",
    passage_prefix="passage: ",
)
GTE = Model(
    "gte",
    "Alibaba-NLP/gte-modernbert-base",
    "e7f32e3c00f91d699e8c43b53106206bcc72bb22",
    768,
)
MARCO = Reranker("cross-encoder/ms-marco-MiniLM-L6-v2", "233902d25c440f23af6f7d6e94d2946bac0bee0a")
MARCO_4 = Reranker(
    "cross-encoder/ms-marco-MiniLM-L4-v2", "777b2f369bc1c2f850df8bd367ed1654bda4497b"
)
MARCO_2 = Reranker(
    "cross-encoder/ms-marco-MiniLM-L2-v2", "1b5cd67b15209f24824c50370e0397743aa9b787"
)
MXBAI = Reranker("mixedbread-ai/mxbai-rerank-xsmall-v1", "b5c6e9da73abc3711f593f705371cdbe9e0fe422")


@dataclass(frozen=True)
class Setting:
    """One way to search. Without anything else it is the search of milestone 4.4."""

    model: Model = MINILM
    vectors: bool = True
    keywords: bool = False
    reranker: Reranker | None = None
    candidates: int = 30  # What the reranker gets.
    rare_words: bool = False  # Whether keywords count more if few readable chunks have them.
    keyword_weight: float = 1.0  # In the fusion, where the vectors have the weight 1.


SETTINGS: dict[str, Setting] = {
    "current": Setting(),
    # 1. Keyword search
    "keywords-only": Setting(vectors=False, keywords=True),
    "keywords": Setting(keywords=True),
    # 2. Other embedding models
    "bge": Setting(BGE),
    "e5": Setting(E5),
    "arctic": Setting(ARCTIC),
    # 3. A reranker
    "marco-20": Setting(reranker=MARCO, candidates=20),
    "marco-30": Setting(reranker=MARCO),
    "marco4-20": Setting(reranker=MARCO_4, candidates=20),
    "marco4-30": Setting(reranker=MARCO_4),
    "marco2-20": Setting(reranker=MARCO_2, candidates=20),
    "marco2-30": Setting(reranker=MARCO_2),
    "mxbai-20": Setting(reranker=MXBAI, candidates=20),
    "mxbai-30": Setting(reranker=MXBAI),
    # 4. Combinations
    "arctic-marco4-20": Setting(ARCTIC, reranker=MARCO_4, candidates=20),
    "arctic-marco-20": Setting(ARCTIC, reranker=MARCO, candidates=20),
    "arctic-mxbai-20": Setting(ARCTIC, reranker=MXBAI, candidates=20),
    "arctic-keywords": Setting(ARCTIC, keywords=True),
    "arctic-keywords-marco4-20": Setting(ARCTIC, True, True, MARCO_4, 20),
    # The last round
    "arctic-rare": Setting(ARCTIC, keywords=True, rare_words=True),
    "arctic-rare-low": Setting(ARCTIC, keywords=True, rare_words=True, keyword_weight=0.2),
    "e5-base": Setting(E5_BASE),
    "gte": Setting(GTE),
    "e5-base-rare-low": Setting(E5_BASE, keywords=True, rare_words=True, keyword_weight=0.2),
}

MAY_READ = "c.label IN (SELECT r.label FROM kb.label_readers r WHERE r.role = %(role)s)"
_COLUMNS = """
    SELECT c.id AS chunk_id, c.document_id, d.kind, d.title, d.container, d.authors, d.status,
           d.updated_at, c.heading, c.text, c.message_timestamps"""
BY_VECTOR = f"""{_COLUMNS}, 1 - (c.embedding <=> %(vector)s::vector) AS similarity
    FROM kb.chunks c
    JOIN kb.documents d ON d.external_id = c.document_id
    WHERE c.embedding_model = %(model)s
      AND {MAY_READ}
    ORDER BY c.embedding <=> %(vector)s::vector, c.id
    LIMIT %(k)s
"""
# A text needs only one of the words. The 1 divides the rank by the logarithm of the length.
BY_KEYWORDS = f"""{_COLUMNS}, ts_rank(c.words, q.words, 1)::float8 AS similarity
    FROM kb.chunks c
    JOIN kb.documents d ON d.external_id = c.document_id
    CROSS JOIN (
        SELECT replace(plainto_tsquery('english', %(question)s)::text, ' & ', ' | ')::tsquery
               AS words
    ) q
    WHERE c.words @@ q.words
      AND {MAY_READ}
    ORDER BY similarity DESC, c.id
    LIMIT %(k)s
"""

# BM25 with its usual constants. "allowed" comes first, and everything after it, also how rare a
# word is and how long a text usually is, sees nothing but the chunks that the role may read.
BY_RARE_WORDS = f"""
    WITH asked AS (
        SELECT replace(plainto_tsquery('english', %(question)s)::text, ' & ', ' | ')::tsquery
               AS any_word,
               tsvector_to_array(to_tsvector('english', %(question)s)) AS words
    ), allowed AS MATERIALIZED (
        SELECT c.id, c.words, c.word_count FROM kb.chunks c WHERE {MAY_READ}
    ), usual AS (
        SELECT count(*)::float8 AS chunks, avg(word_count)::float8 AS length FROM allowed
    ), hits AS (
        SELECT a.id, a.word_count, w.lexeme, cardinality(w.positions) AS times
        FROM allowed a
        CROSS JOIN asked
        CROSS JOIN LATERAL unnest(a.words) AS w(lexeme, positions, weights)
        WHERE a.words @@ asked.any_word AND w.lexeme = ANY (asked.words)
    ), rarity AS (
        SELECT h.lexeme, ln(1 + (u.chunks - count(*) + 0.5) / (count(*) + 0.5)) AS weight
        FROM hits h CROSS JOIN usual u
        GROUP BY h.lexeme, u.chunks
    ), scores AS (
        SELECT h.id, round(sum(r.weight * h.times * 2.2
               / (h.times + 1.2 * (0.25 + 0.75 * h.word_count / u.length)))::numeric, 9) AS score
        FROM hits h JOIN rarity r USING (lexeme) CROSS JOIN usual u
        GROUP BY h.id
        ORDER BY score DESC, h.id
        LIMIT %(k)s
    )
    {_COLUMNS}, s.score::float8 AS similarity
    FROM scores s
    JOIN kb.chunks c ON c.id = s.id
    JOIN kb.documents d ON d.external_id = c.document_id
    WHERE {MAY_READ}
    ORDER BY s.score DESC, c.id
"""  # noqa: S608


def fuse(
    lists: Sequence[Sequence[SearchResult]], weights: Sequence[float] = (1, 1)
) -> list[SearchResult]:
    """Reciprocal rank fusion. Only the ranks count, because the scores are not comparable."""
    scores: dict[str, float] = {}
    results: dict[str, SearchResult] = {}
    for found, weight in zip(lists, weights, strict=True):
        for rank, result in enumerate(found, 1):
            score = scores.get(result.chunk_id, 0.0)
            scores[result.chunk_id] = score + weight / (_FUSION + rank)
            results.setdefault(result.chunk_id, result)
    return [results[name] for name in sorted(scores, key=lambda name: (-scores[name], name))]


def search(
    connection: Connection, setting: Setting, question: str, role: str, k: int
) -> list[SearchResult]:
    amount = setting.candidates if setting.reranker else k
    both = setting.vectors and setting.keywords
    values = {"question": question, "role": role, "k": _PER_LIST if both else amount}
    lists = []
    with connection.transaction(), connection.cursor(row_factory=class_row(SearchResult)) as cursor:
        cursor.execute("SELECT set_config('copilot.role', %s, true)", (role,))
        if setting.vectors:
            vector = str(setting.model.embed_question(question))
            query = {**values, "vector": vector, "model": setting.model.model}
            lists.append(cursor.execute(BY_VECTOR, query).fetchall())
        if setting.keywords:
            by_words = BY_RARE_WORDS if setting.rare_words else BY_KEYWORDS
            lists.append(cursor.execute(by_words, values).fetchall())
    found = fuse(lists, (1, setting.keyword_weight))[:amount] if both else lists[0]
    return (setting.reranker.order(question, found) if setting.reranker else found)[:k]


def _database(model: Model) -> MigrationSettings:
    return MigrationSettings(db_name=_DATABASE + model.key)


def prepare(sets: QuestionSets, model: Model) -> MigrationSettings:
    """Create the database of the model, or bring it up to date."""
    settings = _database(model)
    with connect_as_admin(MigrationSettings()) as connection:
        name = settings.db_name
        found = connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
        if found.fetchone() is None:
            connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    bootstrap(settings)
    apply_migrations(settings)
    with connect_as_admin(settings) as connection, tempfile.TemporaryDirectory() as folder:
        copy_label_rules(connection, sets.permissions)
        if connection.execute("SELECT 1 FROM kb.chunks LIMIT 1").fetchone() is None:
            size = sql.Literal(model.dimension)
            connection.execute(
                sql.SQL("ALTER TABLE kb.chunks ALTER embedding TYPE vector({})").format(size)
            )
        export(sets.larkfield, Path(folder), for_ingest=True)
        ingest(connection, ExportedFiles(Path(folder)), model)
        connection.execute("ALTER TABLE kb.chunks ADD COLUMN IF NOT EXISTS words tsvector")
        connection.execute("""
            UPDATE kb.chunks c
            SET words = to_tsvector('english', d.title || E'\\n' || c.heading || E'\\n' || c.text)
            FROM kb.documents d WHERE d.external_id = c.document_id AND c.words IS NULL
        """)
        connection.execute("ALTER TABLE kb.chunks ADD COLUMN IF NOT EXISTS word_count int")
        connection.execute("""
            UPDATE kb.chunks c
            SET word_count = (SELECT coalesce(sum(cardinality(w.positions)), 0)
                              FROM unnest(c.words) AS w(lexeme, positions, weights))
            WHERE c.word_count IS NULL
        """)
        connection.execute("VACUUM ANALYZE kb.chunks")
    return settings


@contextmanager
def connect_as_app(settings: MigrationSettings) -> Iterator[Connection]:
    with psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=APP_ROLE,
        password=settings.db_app_password.get_secret_value(),
        autocommit=True,
    ) as connection:
        yield connection


def run(sets: QuestionSets, name: str, side: str) -> dict[str, Any]:
    setting = SETTINGS[name]
    with connect_as_app(prepare(sets, setting.model)) as connection:
        seconds: list[float] = []

        def find(question: str, role: str, k: int) -> list[SearchResult]:
            started = time.perf_counter()
            results = search(connection, setting, question, role, k)
            seconds.append(time.perf_counter() - started)
            return results

        for question in counted_questions(sets, side)[:5]:  # Loads the models.
            find(question.question, question.role, 10)
        seconds.clear()
        outcomes = measure(sets, side, find)
    return {
        "setting": name,
        "embedding_model": setting.model.model if setting.vectors else None,
        "keywords": setting.keywords,
        "rare_words": setting.rare_words,
        "keyword_weight": setting.keyword_weight if setting.keywords else None,
        "reranker": f"{setting.reranker.name}@{setting.reranker.revision}"
        if setting.reranker
        else None,
        "candidates": setting.candidates if setting.reranker else None,
        "questions": len(outcomes),
        "found_within_5": sum(outcome.found_within(5) for outcome in outcomes),
        "found_within_10": sum(outcome.found_within(10) for outcome in outcomes),
        "by_category": {
            category: [sum(o.found_within(5) for o in group), len(group)]
            for category, group in _groups(outcomes).items()
        },
        "search_milliseconds": {"searches": len(seconds), **percentiles(seconds)},
        # The misses on the side "check" stay hidden, so that nobody tunes to them.
        "missed_at_5": [
            o.question.id for o in outcomes if side != "check" and not o.found_within(5)
        ],
    }


def _groups(outcomes: Sequence[Outcome]) -> dict[str, list[Outcome]]:
    groups: dict[str, list[Outcome]] = {}
    for outcome in outcomes:
        groups.setdefault(outcome.question.category, []).append(outcome)
    return groups


def print_result(
    sets: QuestionSets, side: str, result: dict[str, Any], current: dict[str, Any]
) -> None:
    timing, total = result["search_milliseconds"], result["questions"]
    print(
        f"{result['setting']:<22} @5 {result['found_within_5']:>3}/{total}  "
        f"@10 {result['found_within_10']:>3}/{total}  p95 {timing['p95']:>6} ms  "
        + ", ".join(f"{c} {n}/{of}" for c, (n, of) in result["by_category"].items())
    )
    questions = {q.id: q for q in sets.questions["search"]}
    if side == "check":
        return
    before, now = set(current["missed_at_5"]), set(result["missed_at_5"])
    for title, ids in (("fixed", before - now), ("broke", now - before)):
        counts = Counter(questions[name].category for name in ids)
        listed = ", ".join(f"{n} {category}" for category, n in sorted(counts.items()))
        print(f"    {title} {len(ids)}: {listed} {' '.join(sorted(ids))}", flush=True)


def drop() -> None:
    with connect_as_admin(MigrationSettings()) as connection:
        for model in {setting.model.key for setting in SETTINGS.values()}:
            name = sql.Identifier(_DATABASE + model)
            connection.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name))


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.search_lab")
    parser.add_argument("settings", nargs="*", metavar="setting", help=", ".join(SETTINGS))
    parser.add_argument("--side", choices=["search", "tune"], default="search")
    parser.add_argument("--check", metavar="setting", help="ask the check questions, only once")
    parser.add_argument("--drop", action="store_true", help="delete the databases of the lab")
    arguments = parser.parse_args()
    if arguments.drop:
        drop()
        return 0
    side: str = "check" if arguments.check else arguments.side
    names = [arguments.check] if arguments.check else arguments.settings or list(SETTINGS)
    if unknown := set(names) - SETTINGS.keys():
        print(f"unknown settings: {', '.join(sorted(unknown))}")
        return 2
    sets = load_question_sets()
    now = datetime.now(UTC)
    results = []
    # The current search always runs too, for a comparison under the same load.
    for name in dict.fromkeys(["current", *names]):
        results.append(run(sets, name, side))
        print_result(sets, side, results[-1], results[0])
    report = {
        "date": now.isoformat(timespec="seconds"),
        "commit": current_commit(),
        "set": describe_set(sets, side),
        "chunk_tokens": CHUNK_TOKENS,
        "settings": results,
    }
    path = RESULTS / f"search-lab-{now:%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
