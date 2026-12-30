"""Tests for the questions of the final search test."""

from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from fakes import FakeEmbedder

from copilot.search import SearchResult
from evaluation.final_questions import check_final, rank_of_source
from evaluation.passage_draw import all_passages, contains, draw, places_of_facts, used_facts
from evaluation.questions import PassageSource, QuestionSets


def problems_with(sets: QuestionSets, **changes: object) -> list[str]:
    first, *others = sets.final
    return check_final(replace(sets, final=(first.model_copy(update=changes), *others)))


def test_questions_keep_the_rules(sets: QuestionSets) -> None:
    assert check_final(sets) == []
    assert len(sets.final) == 240


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"question": "is it true that On Fridays there is silence"}, "gives away its own answer"),
        ({"question": "what about The team and the radio"}, "copies 'The team'"),
        ({"question": "why is there no news from Project Lanternfish"}, "may not know"),
        ({"detail": "On Mondays there is silence"}, "has a source without its detail"),
        ({"role": "admin"}, "intern needs 49 documents"),
        ({"id": "FINL-999"}, "numbered without a gap"),
        ({"kind": "slack"}, "has the wrong kind"),
        ({"sources": (PassageSource(document="drive-1", heading="x"),)}, "does not exist"),
    ],
)
def test_broken_rules_are_found(
    sets: QuestionSets, changes: dict[str, object], problem: str
) -> None:
    assert any(problem in found for found in problems_with(sets, **changes))


def test_question_like_a_golden_one_is_refused(sets: QuestionSets) -> None:
    golden = sets.questions["golden"][0]
    assert any(
        f"{golden.id} and FINL-001 are too similar" in problem
        for problem in problems_with(sets, question=golden.question)
    )


def test_only_a_source_with_the_detail_counts(sets: QuestionSets) -> None:
    question = sets.final[0]
    source = question.sources[-1]

    def result(document: str, heading: str, text: str) -> SearchResult:
        return SearchResult(
            chunk_id="",
            document_id=document,
            kind="document",
            title="",
            container="",
            authors=[],
            status="active",
            updated_at=datetime(2026, 1, 1, tzinfo=UTC),
            heading=heading,
            text=text,
            message_timestamps=[],
            similarity=1.0,
        )

    other = result("drive-other", source.heading, question.detail)
    cut = result(source.document, source.heading, "Another part of the same section.")
    right = result(source.document, source.heading, question.detail.replace(" ", "\n"))
    assert rank_of_source(question, [other, cut]) is None
    assert rank_of_source(question, [other, cut, right]) == 3


def test_draw_keeps_its_rules(sets: QuestionSets) -> None:
    passages = all_passages(sets.larkfield, FakeEmbedder(max_tokens=10_000))
    drawn = draw(sets, passages, sets.permissions)
    assert drawn == draw(sets, list(reversed(passages)), sets.permissions)

    everything = [p for kinds in drawn.values() for found in kinds.values() for p in found]
    used = places_of_facts(sets, used_facts(sets))
    assert len({p.id for p in everything}) == len(everything)
    assert max(Counter(p.document_id for p in everything).values()) == 2
    assert not any(contains(p, used) or p.status != "active" for p in everything)
    for role, kinds in drawn.items():
        assert all(
            sets.permissions.can_read(role, p.label) for found in kinds.values() for p in found
        )
        assert len(kinds[False]) >= 49
        assert len(kinds[True]) >= 11
