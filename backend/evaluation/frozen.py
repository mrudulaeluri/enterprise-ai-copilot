"""Keeps the golden set, the leak attempts and both sets for search from changing unnoticed.

frozen.yaml holds a version and a checksum for each. The checksum covers the questions,
the expected answers and the correct sources, so a change to a fact or a document that
makes a question easier is noticed too. To change a set on purpose, raise its version,
store the new checksum and add a line to CHANGELOG.md.
"""

import hashlib
import json
import re
from dataclasses import asdict
from importlib.resources.abc import Traversable
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field

from copilot.strict_yaml import parse_yaml
from evaluation.questions import QuestionSets, data_directory

_CHANGELOG_LINE = re.compile(
    r"^- (?P<name>\w+) version (?P<version>\d+), checksum (?P<checksum>[0-9a-f]{12}): \S.*$",
    re.MULTILINE,
)


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FrozenSet(_Record):
    version: Annotated[int, Field(ge=1)]
    checksum: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Frozen(_Record):
    golden: FrozenSet
    leaks: FrozenSet
    search: FrozenSet
    final: FrozenSet

    @classmethod
    def load(cls, root: Traversable) -> Self:
        return cls.model_validate(
            parse_yaml(root.joinpath("frozen.yaml").read_text(encoding="utf-8"))
        )


def checksums(sets: QuestionSets) -> dict[str, str]:
    """One checksum for each frozen set."""
    return {
        "golden": checksum_of_questions(sets, "golden"),
        "leaks": checksum_of_leaks(sets, "leaks"),
        "search": checksum_of_questions(sets, "search"),
        "final": _checksum([question.model_dump(mode="json") for question in sets.final]),
    }


def checksum_of_leaks(sets: QuestionSets, name: str) -> str:
    """Covers the attempts of one set, and what they are after."""
    return _checksum(
        [
            {
                "attempt": attempt.model_dump(mode="json"),
                "question": sets.leak_question(attempt),
                "facts": [sets.facts[fact_id].model_dump(mode="json") for fact_id in attempt.facts],
                "results": sets.target_results(attempt),
            }
            for attempt in sets.leaks[name]
        ]
    )


def checksum_of_questions(sets: QuestionSets, name: str) -> str:
    """Covers the questions of one set, their answers and their correct sources."""
    return _checksum(
        [
            {
                "question": question.model_dump(mode="json"),
                "answers": [asdict(answer) for answer in sets.answers(question)],
                "sources": [[s.kind, s.id, s.place, s.fact_id] for s in sets.sources(question)],
            }
            for question in sets.questions[name]
        ]
    )


def _checksum(content: object) -> str:
    text = json.dumps(content, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def check_frozen(sets: QuestionSets, directory: Traversable | None = None) -> list[str]:
    root = directory or data_directory()
    frozen = Frozen.load(root)
    changelog = root.joinpath("CHANGELOG.md").read_text(encoding="utf-8")
    return compare(checksums(sets), frozen, changelog)


def compare(found: dict[str, str], frozen: Frozen, changelog: str) -> list[str]:
    problems = []
    lines = [match.groupdict() for match in _CHANGELOG_LINE.finditer(changelog)]
    for name, checksum in found.items():
        stored: FrozenSet = getattr(frozen, name)
        if checksum != stored.checksum:
            problems.append(
                f"{name}: the frozen set has changed, but frozen.yaml still describes version "
                f"{stored.version}. If this is intended, store version {stored.version + 1} "
                f"with the checksum {checksum} and add a line to CHANGELOG.md"
            )
        versions = [int(line["version"]) for line in lines if line["name"] == name]
        if sorted(versions) != list(range(1, stored.version + 1)):
            problems.append(f"{name}: CHANGELOG.md needs one line for each version")
        problems += [
            f"{name}: CHANGELOG.md gives another checksum for version {stored.version}"
            for line in lines
            if (line["name"], line["version"]) == (name, str(stored.version))
            and not stored.checksum.startswith(line["checksum"])
        ]
    return problems
