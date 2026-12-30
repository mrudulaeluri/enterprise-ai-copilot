"""Measure how often search finds the texts that a question needs.

Run with: python -m evaluation.recall --system naive

A question counts as found if every fact that it needs has a correct source among the
first k results. Questions that need no text are left out: those about orders alone, and
those without an answer. The script uses the practice questions. The golden questions are
reserved for a milestone, so that nobody tunes the search to them by accident:
"--set golden" is refused unless "--milestone <name>" says which one it is.

The search questions have two sides. "tune" is for comparing settings, and "check" is asked only
for the chosen setting, so it needs a milestone too and does not list its misses.
"""

import argparse
import json
import statistics
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from psycopg import Connection

from copilot.chunking import CHUNKING_VERSION
from copilot.config import MigrationSettings, Settings
from copilot.database import connect_as_admin
from copilot.embeddings import E5Embedder, Embedder
from copilot.exported_files import ExportedFiles
from copilot.ingest import find_changes
from copilot.permissions import Permissions
from copilot.search import SearchResult
from evaluation.frozen import Frozen, check_frozen, checksum_of_questions
from evaluation.minilm import MiniLmEmbedder
from evaluation.naive_search import search_everything
from evaluation.own_index import naive_index
from evaluation.permissions_answer import SearchForRole, search_for_roles
from evaluation.questions import Question, QuestionSets, Source, data_directory, load_question_sets
from evaluation.search_split import split
from larkfield.export import export, external_id
from larkfield.load import Larkfield

RESULTS = Path(__file__).parent / "results"
SEARCH_SIDES = ("tune", "check")
_RESERVED = ("golden", "check")
CUTOFFS = (5, 10)
_ROUNDS = 5  # Each question is searched this often, for a steadier time.


class RecallError(RuntimeError):
    """The measurement would be wrong, or it is not allowed."""


@dataclass(frozen=True, slots=True)
class Outcome:
    question: Question
    results: list[SearchResult]
    # For each fact, the rank of its first correct source, if there is one.
    ranks: dict[str, int | None]

    def found_within(self, k: int) -> bool:
        return all(rank is not None and rank <= k for rank in self.ranks.values())


def counted_questions(sets: QuestionSets, name: str) -> list[Question]:
    """The questions that need at least one fact from a text."""
    return [question for question in questions_in(sets, name) if question.facts]


def questions_in(sets: QuestionSets, name: str) -> Sequence[Question]:
    """A set, or one side of the search questions."""
    return split(sets.questions["search"])[name] if name in SEARCH_SIDES else sets.questions[name]


def states_fact(result: SearchResult, source: Source, forms: Sequence[str]) -> bool:
    """Whether the chunk is the part of this source that contains the fact."""
    if source.kind == "message":
        in_channel = source.place.startswith(f"{result.container} (")
        return in_channel and source.id in result.message_timestamps
    in_section = result.document_id == external_id(source.id) and result.heading == source.place
    # A long section has several chunks, and only some of them state the fact.
    text = " ".join(result.text.split()).casefold()
    return in_section and any(form.casefold() in text for form in forms)


def measure(sets: QuestionSets, name: str, find: SearchForRole) -> list[Outcome]:
    outcomes = []
    for question in counted_questions(sets, name):
        results = find(question.question, question.role, max(CUTOFFS))
        ranks: dict[str, int | None] = {}
        for fact_id in question.facts:
            fact = sets.facts[fact_id]
            forms = (fact.value, *fact.accepted, *fact.search_terms)
            sources = sets.fact_sources(fact_id, question.role)
            ranks[fact_id] = next(
                (
                    rank
                    for rank, result in enumerate(results, 1)
                    if any(states_fact(result, source, forms) for source in sources)
                ),
                None,
            )
        outcomes.append(Outcome(question, results, ranks))
    return outcomes


def recall(outcomes: Sequence[Outcome], k: int) -> float:
    return sum(outcome.found_within(k) for outcome in outcomes) / len(outcomes)


def by_category(outcomes: Sequence[Outcome]) -> dict[str, list[Outcome]]:
    groups: dict[str, list[Outcome]] = defaultdict(list)
    for outcome in outcomes:
        groups[outcome.question.category].append(outcome)
    return dict(groups)


def percentiles(seconds: Sequence[float]) -> dict[str, float]:
    """p50 and p95 in milliseconds."""
    cuts = statistics.quantiles(seconds, n=100, method="inclusive")
    return {"p50": round(cuts[49] * 1000, 1), "p95": round(cuts[94] * 1000, 1)}


def measure_time(find: SearchForRole, questions: Sequence[Question]) -> dict[str, float]:
    find(
        questions[0].question, questions[0].role, max(CUTOFFS)
    )  # The first search also loads the model.
    seconds = []
    for _ in range(_ROUNDS):
        for question in questions:
            started = time.perf_counter()
            find(question.question, question.role, max(CUTOFFS))
            seconds.append(time.perf_counter() - started)
    return {"searches": len(seconds), **percentiles(seconds)}


def check_allowed(name: str, milestone: str | None) -> None:
    if name in _RESERVED and not milestone:
        raise RecallError(f"the {name} set is reserved, name the milestone with --milestone")
    if name not in _RESERVED and milestone:
        raise RecallError("--milestone is only for the golden set and the check set")


def check_index(connection: Connection, larkfield: Larkfield, embedder: Embedder) -> None:
    """Refuse to measure an index that does not match the current texts and settings."""
    with tempfile.TemporaryDirectory() as folder:
        export(larkfield, Path(folder), for_ingest=True)
        changes = find_changes(connection, ExportedFiles(Path(folder)), embedder)
    if not changes.is_empty:
        raise RecallError('the index is out of date, run "make ingest" first')


def check_rules(connection: Connection, permissions: Permissions) -> None:
    """Refuse to measure with other rules than those in permissions.yaml."""
    rows = connection.execute("SELECT role, label FROM kb.label_readers").fetchall()
    if set(rows) != {
        (role, label) for label, roles in permissions.readers.items() for role in roles
    }:
        raise RecallError('the label rules in the database are out of date, run "make up" first')


@contextmanager
def naive_search(sets: QuestionSets, embedder: Embedder) -> Iterator[SearchForRole]:
    with connect_as_admin(naive_index(sets.larkfield, sets.permissions, embedder)) as connection:

        def find(question: str, role: str, k: int) -> list[SearchResult]:
            del role  # The baseline ignores who is asking.
            return search_everything(connection, embedder, question, k)

        yield find


@contextmanager
def permissions_search(sets: QuestionSets, embedder: Embedder) -> Iterator[SearchForRole]:
    with connect_as_admin(MigrationSettings()) as connection:
        check_index(connection, sets.larkfield, embedder)
        check_rules(connection, sets.permissions)
    with search_for_roles(Settings(), embedder) as find:
        yield find


SYSTEMS: dict[str, Callable[[QuestionSets, Embedder], AbstractContextManager[SearchForRole]]] = {
    "naive": naive_search,
    "permissions": permissions_search,
}
# The baseline keeps the model that it had, so that its results stay comparable.
EMBEDDERS: dict[str, Callable[[], Embedder]] = {
    "naive": MiniLmEmbedder,
    "permissions": E5Embedder,
}


def describe_set(sets: QuestionSets, name: str) -> dict[str, Any]:
    """The practice set has no version, so its checksum has to identify it."""
    version = None
    file = "search" if name in SEARCH_SIDES else name
    if file != "practice":
        if problems := check_frozen(sets):
            raise RecallError(problems[0])
        frozen = Frozen.load(data_directory())
        version = (frozen.golden if file == "golden" else frozen.search).version
    return {"name": name, "version": version, "checksum": checksum_of_questions(sets, file)}


def current_commit(folder: Path = Path(__file__).parent) -> dict[str, Any]:
    """The flag ignores the saved results. They are written by the measurements themselves, and
    they do not change what is measured."""

    def git(*arguments: str) -> str:
        command = ["git", *arguments]
        return subprocess.run(  # noqa: S603
            command, cwd=folder, check=True, capture_output=True, text=True
        ).stdout.strip()

    changes = git("status", "--short", "--untracked-files=all", "--", ":/", ":(exclude)results")
    return {"id": git("rev-parse", "HEAD"), "uncommitted_changes": bool(changes)}


def as_report(sets: QuestionSets, name: str, outcomes: Sequence[Outcome]) -> dict[str, Any]:
    """The part of the result that depends only on the questions and the index."""

    def scores(group: Sequence[Outcome]) -> dict[str, Any]:
        return {
            "questions": len(group),
            **{f"recall@{k}": round(recall(group, k), 4) for k in CUTOFFS},
        }

    return {
        "questions_in_set": len(questions_in(sets, name)),
        "questions_left_out": len(questions_in(sets, name)) - len(outcomes),
        "overall": scores(outcomes),
        "by_category": {c: scores(group) for c, group in by_category(outcomes).items()},
        "misses": [
            {
                "question_id": outcome.question.id,
                "category": outcome.question.category,
                "role": outcome.question.role,
                "question": outcome.question.question,
                "rank_of_each_fact": outcome.ranks,
                "missed_at": [k for k in CUTOFFS if not outcome.found_within(k)],
                "found_instead": [
                    {
                        "title": result.title,
                        "heading": result.heading,
                        "status": result.status,
                        "similarity": round(result.similarity, 3),
                    }
                    for result in outcome.results
                ],
            }
            for outcome in outcomes
            if name != "check" and not all(outcome.found_within(k) for k in CUTOFFS)
        ],
    }


def print_report(report: dict[str, Any]) -> None:
    print(
        f"{report['set']['name']} set, {report['system']} search: "
        f"{report['overall']['questions']} of {report['questions_in_set']} questions counted, "
        f"{report['questions_left_out']} need no text and are left out\n"
    )
    print(f"{'':<14}{'questions':>10}" + "".join(f"{f'recall@{k}':>11}" for k in CUTOFFS))
    for name, scores in [*report["by_category"].items(), ("all", report["overall"])]:
        cells = "".join(f"{scores[f'recall@{k}']:>11.3f}" for k in CUTOFFS)
        print(f"{name:<14}{scores['questions']:>10}{cells}")
    timing = report["search_milliseconds"]
    print(
        f"\n{timing['searches']} searches: p50 {timing['p50']} ms, p95 {timing['p95']} ms, "
        "including the embedding of the question"
    )
    if report["set"]["name"] == "check":
        return
    print(f"\nMISSES ({len(report['misses'])})")
    for miss in report["misses"]:
        ranks = ", ".join(
            f"{fact_id} {'not in the results' if rank is None else f'at rank {rank}'}"
            for fact_id, rank in miss["rank_of_each_fact"].items()
        )
        cutoffs = " and ".join(f"@{k}" for k in miss["missed_at"])
        print(f"\n{miss['question_id']} ({miss['category']}, {miss['role']}), missed {cutoffs}")
        print(f"  {miss['question']}\n  needed: {ranks}\n  found instead:")
        for rank, result in enumerate(miss["found_instead"][: CUTOFFS[0]], 1):
            note = " (superseded)" if result["status"] == "superseded" else ""
            print(
                f"    {rank}. {result['similarity']:.3f} {result['title']}{note} | "
                f"{result['heading']}"
            )


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.recall")
    parser.add_argument("--set", choices=["practice", "golden", *SEARCH_SIDES], default="practice")
    parser.add_argument("--system", choices=sorted(SYSTEMS), default="naive")
    parser.add_argument("--milestone", help="required for golden and check, for example 3.6")
    arguments = parser.parse_args()
    name: str = arguments.set
    try:
        check_allowed(name, arguments.milestone)
        sets = load_question_sets()
        embedder = EMBEDDERS[arguments.system]()
        model, revision = embedder.model.split("@")
        with SYSTEMS[arguments.system](sets, embedder) as find:
            outcomes = measure(sets, name, find)
            now = datetime.now(UTC)
            report = {
                "date": now.isoformat(timespec="seconds"),
                "milestone": arguments.milestone,
                "system": arguments.system,
                "commit": current_commit(),
                "model": model,
                "revision": revision,
                "chunks": {"version": CHUNKING_VERSION, "max_tokens": embedder.max_tokens},
                "set": describe_set(sets, name),
                "search_milliseconds": measure_time(find, counted_questions(sets, name)),
                **as_report(sets, name, outcomes),
            }
    except RecallError as error:
        print(f"REFUSED: {error}")
        return 1
    print_report(report)
    RESULTS.mkdir(exist_ok=True)
    # The results of the baseline keep the names that they had before there was another system.
    label = name if arguments.system == "naive" else f"{name}-{arguments.system}"
    path = RESULTS / f"{label}-{now:%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\nSaved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
