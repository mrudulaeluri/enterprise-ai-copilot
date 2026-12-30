"""Draws the passages that the questions of the final search test are about.

Run with: python -m evaluation.passage_draw [how many documents and conversations per role]

The order is random but fixed. Some passages are left out, see draw(). Whoever writes the
questions goes through the list of a role from the top, and takes the next passage when a
passage allows no clear question.
"""

import argparse
import random
import tempfile
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from copilot.embeddings import Embedder
from copilot.exported_files import ExportedFiles
from copilot.ingest import read_entries
from copilot.permissions import Permissions
from evaluation.minilm import MiniLmEmbedder
from evaluation.questions import QuestionSets, load_question_sets
from larkfield.export import export, external_id
from larkfield.load import Larkfield

_SEED = 240
PER_DOCUMENT = 2
# Of 60 questions for each role. In the golden set, 25 of 135 questions about texts are for Slack.
DOCUMENTS, CONVERSATIONS = 49, 11


@dataclass(frozen=True, slots=True)
class Passage:
    """A chunk of the index, as search returns it."""

    id: str
    document_id: str
    title: str
    heading: str
    text: str
    label: str
    status: str
    is_slack: bool
    message_timestamps: tuple[str, ...]


def all_passages(larkfield: Larkfield, embedder: Embedder) -> list[Passage]:
    """Made from the files of Larkfield, like the index itself."""
    with tempfile.TemporaryDirectory() as folder:
        export(larkfield, Path(folder), for_ingest=True)
        entries, _ = read_entries(ExportedFiles(Path(folder)))
    return [
        Passage(
            chunk.id,
            entry.external_id,
            entry.title,
            chunk.heading,
            chunk.text,
            entry.label,
            entry.status,
            entry.kind != "document",
            chunk.message_timestamps,
        )
        for entry in entries
        for chunk in entry.chunks(embedder)
    ]


def places_of_facts(sets: QuestionSets, facts: set[str]) -> set[tuple[str, str]]:
    """The sections and messages that state one of these facts, also with an earlier value."""
    places = set()
    for fact_id in facts:
        for document, reference in sets.documents_with[fact_id]:
            places.add((external_id(document.id), reference.section or document.title))
        for message, _ in sets.messages_with[fact_id]:
            places.add((message.channel_id, message.ts))
    return places


def contains(passage: Passage, places: set[tuple[str, str]]) -> bool:
    if passage.is_slack:
        channel = passage.document_id.partition(":")[0]
        return any((channel, ts) in places for ts in passage.message_timestamps)
    return (passage.document_id, passage.heading) in places


def used_facts(sets: QuestionSets) -> set[str]:
    return {f for name in ("golden", "search") for q in sets.questions[name] for f in q.facts}


def draw(
    sets: QuestionSets, passages: Sequence[Passage], permissions: Permissions
) -> dict[str, dict[bool, list[Passage]]]:
    """For each role a list of documents (False) and of Slack conversations (True).

    Left out are superseded documents, passages with a fact that a golden or a tuning question
    uses, and all but two passages of a document. The roles take turns, and no passage is
    drawn twice.
    """
    places = places_of_facts(sets, used_facts(sets))
    pool = sorted(
        (p for p in passages if p.status == "active" and not contains(p, places)),
        key=lambda p: p.id,
    )
    random.Random(_SEED).shuffle(pool)  # noqa: S311
    drawn: dict[str, dict[bool, list[Passage]]] = {
        role: {False: [], True: []} for role in permissions.roles
    }
    taken: Counter[str] = Counter()
    while pool:
        before = len(pool)
        for role in permissions.roles:
            for kind in (False, True):
                found = next(
                    (
                        p
                        for p in pool
                        if p.is_slack == kind
                        and permissions.can_read(role, p.label)
                        and taken[p.document_id] < PER_DOCUMENT
                    ),
                    None,
                )
                if found:
                    pool.remove(found)
                    taken[found.document_id] += 1
                    drawn[role][kind].append(found)
        if len(pool) == before:
            break
    return drawn


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.passage_draw")
    parser.add_argument("documents", type=int, nargs="?", default=DOCUMENTS)
    parser.add_argument("conversations", type=int, nargs="?", default=CONVERSATIONS)
    amounts = parser.parse_args()
    sets = load_question_sets()
    drawn = draw(sets, all_passages(sets.larkfield, MiniLmEmbedder()), sets.permissions)
    for role, kinds in drawn.items():
        for kind, amount in ((False, amounts.documents), (True, amounts.conversations)):
            for number, passage in enumerate(kinds[kind][:amount], 1):
                name = f"{role}-{'slack' if kind else 'document'}-{number}"
                print(f"\n[{name}] {passage.id[:12]} {passage.title} | {passage.heading}")
                print(passage.text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
