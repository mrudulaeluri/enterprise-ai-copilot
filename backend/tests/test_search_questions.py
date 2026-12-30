"""Tests for the split of the search questions, and for how they may be used."""

from collections import Counter

import pytest

from evaluation.question_checks import check_nothing_shared
from evaluation.questions import QuestionSets
from evaluation.recall import RecallError, as_report, check_allowed, describe_set, measure
from evaluation.search_split import split


def test_sides_share_no_fact(sets: QuestionSets) -> None:
    questions = sets.questions["search"]
    sides = split(questions)
    facts = {name: {f for q in side for f in q.facts} for name, side in sides.items()}

    assert not facts["tune"] & facts["check"]
    assert {name: len(side) for name, side in sides.items()} == {"tune": 102, "check": 50}
    assert sorted(q.id for side in sides.values() for q in side) == [q.id for q in questions]
    assert split(questions) == sides


def test_sides_have_every_category_and_role(sets: QuestionSets) -> None:
    for side in split(sets.questions["search"]).values():
        roles = Counter(question.role for question in side)
        assert set(roles) == set(sets.permissions.roles)
        assert max(roles.values()) < 1.5 * min(roles.values())
        assert {q.category for q in side} == {"document", "slack", "two_sources", "changed"}


def test_fact_of_the_golden_set_is_refused(sets: QuestionSets) -> None:
    golden = sets.questions["golden"][0]
    first, *others = sets.questions["search"]
    changed = first.model_copy(update={"facts": golden.facts})
    problems = check_nothing_shared(
        QuestionSets(
            sets.larkfield,
            sets.permissions,
            {**sets.questions, "search": (changed, *others)},
            sets.leaks,
        )
    )
    assert problems == [f"golden and search share {golden.facts[0]}"]


def test_third_use_of_a_fact_is_refused(sets: QuestionSets) -> None:
    first, *others = sets.questions["search"]
    twice = next(fact for fact, n in Counter(f for q in others for f in q.facts).items() if n == 2)
    changed = first.model_copy(update={"facts": (twice,)})
    problems = check_nothing_shared(
        QuestionSets(
            sets.larkfield,
            sets.permissions,
            {**sets.questions, "search": (changed, *others)},
            sets.leaks,
        )
    )
    assert problems == [f"search: {twice} is used 3 times"]


def test_check_side_is_reserved_and_shows_no_misses(sets: QuestionSets) -> None:
    check_allowed("tune", None)
    check_allowed("check", "4.5")
    with pytest.raises(RecallError, match="the check set is reserved"):
        check_allowed("check", None)
    with pytest.raises(RecallError, match="only for the golden set and the check set"):
        check_allowed("tune", "4.5")

    nothing_found = measure(sets, "check", lambda question, role, k: [])
    report = as_report(sets, "check", nothing_found)
    assert report["overall"]["recall@5"] == 0
    assert report["misses"] == []
    assert describe_set(sets, "check")["version"] == 1
