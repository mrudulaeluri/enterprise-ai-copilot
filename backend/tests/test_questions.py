"""Tests for the golden set and the practice set, and for the rules that check them."""

import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

import copilot
from evaluation.calculations import Calculation, CalculationError, period_days, run
from evaluation.question_checks import (
    check_amounts,
    check_ids,
    check_nothing_shared,
    check_questions,
    check_similar_questions,
    question_problems,
    restricted_words,
)
from evaluation.questions import QuestionSets
from evaluation.wording import shared_words, similar_questions

BACKEND = Path(__file__).parents[1]
NO_CANCELLED_ORDERS = Calculation(
    name="order_count", customer="Halden Medical Supply", period="2026-Q3"
)


def with_question(sets: QuestionSets, question_id: str, **changes: Any) -> QuestionSets:
    """The same sets with some fields of one question replaced."""
    questions = {
        name: tuple(q.model_copy(update=changes) if q.id == question_id else q for q in group)
        for name, group in sets.questions.items()
    }
    assert questions != sets.questions
    return replace(sets, questions=questions)


def test_all_questions_follow_every_rule(sets: QuestionSets) -> None:
    assert check_questions(sets) == []


def test_sources_are_current_and_readable(sets: QuestionSets) -> None:
    documents = {document.id: document for document in sets.larkfield.content.documents}
    channels = {f"#{c.name}": c for c in sets.larkfield.content.channels}
    for questions in sets.questions.values():
        for question in questions:
            for source in sets.sources(question):
                if source.kind == "orders":
                    continue
                assert source.fact_id is not None
                fact = sets.facts[source.fact_id]
                assert any(
                    form.casefold() in source.text.casefold()
                    for form in (fact.value, *fact.accepted, *fact.search_terms)
                )
                if source.kind == "document":
                    assert documents[source.id].superseded_by is None
                    label = documents[source.id].label
                else:
                    label = channels[source.place.split()[0]].label
                assert sets.permissions.can_read(question.role, label)


@pytest.mark.parametrize(
    ("question_id", "changes", "expected"),
    [
        ("GOLD-001", {"facts": ("FIN-001",)}, "the role intern cannot read FIN-001 (finance)"),
        ("GOLD-001", {"facts": ("GEN-999",)}, "there is no fact GEN-999"),
        ("GOLD-001", {"facts": ()}, "has the wrong kind of source"),
        ("GOLD-001", {"facts": ("GEN-034",)}, "the answer is not only in documents"),
        ("GOLD-001", {"facts": ("GEN-006",)}, "an older document states another value"),
        ("GOLD-076", {"facts": ("GEN-001",)}, "the answer is also in a document"),
        ("GOLD-121", {"facts": ("GEN-001",)}, "no readable older document states"),
        ("GOLD-101", {"facts": ("GEN-001", "GEN-002")}, "one source is enough: DOC-GEN-001"),
        ("GOLD-161", {"topic": "UNA-999"}, "there is no unanswerable topic UNA-999"),
        ("GOLD-161", {"topic": None}, "exactly the unanswerable questions name a topic"),
        ("GOLD-136", {"role": "intern"}, "cannot see all orders that order_count needs"),
        ("GOLD-148", {"role": "support"}, "cannot see all orders that billed needs"),
        ("GOLD-150", {"role": "support"}, "cannot see all orders that cost needs"),
        ("GOLD-136", {"calculation": NO_CANCELLED_ORDERS}, "somebody forgets the rule for"),
        ("GOLD-136", {"sql": None}, "a calculation needs an SQL query"),
        ("GOLD-136", {"question": "How many orders in 2026?"}, "whether cancelled orders count"),
        ("GOLD-136", {"question": "How many without cancelled?"}, "does not state the period"),
        ("GOLD-001", {"question": "Since 2009, right?"}, "gives away its own answer"),
        ("GOLD-001", {"question": "Was Larkfield Logistics founded in spring?"}, None),
        ("GOLD-013", {"question": "Can it be cancelled free of charge until?"}, "copies the"),
        ("GOLD-001", {"question": "Who is Haverlock Grocers?"}, "mentions 'Haverlock Grocers'"),
    ],
)
def test_mistake_in_a_question_is_found(
    sets: QuestionSets, question_id: str, changes: dict[str, Any], expected: str | None
) -> None:
    changed = with_question(sets, question_id, **changes)
    question = next(q for q in changed.questions["golden"] if q.id == question_id)
    problems = "\n".join(question_problems(sets, question))
    if expected is None:
        assert problems == ""
    else:
        assert expected in problems


@pytest.mark.parametrize(
    ("question_id", "changes", "check", "expected"),
    [
        ("GOLD-002", {"id": "GOLD-001"}, check_ids, "expected the ID GOLD-002, found GOLD-001"),
        ("GOLD-002", {"category": "slack"}, check_amounts, "26 questions in slack, expected 25"),
        ("GOLD-002", {"role": "admin"}, check_amounts, "51 questions from admin, expected 50"),
        ("GOLD-002", {"facts": ("GEN-001",)}, check_nothing_shared, "GEN-001 is used 2 times"),
        ("PRAC-001", {"facts": ("GEN-001",)}, check_nothing_shared, "practice share GEN-001"),
        (
            "GOLD-002",
            {"question": "whos in charge of the customer support side"},
            check_similar_questions,
            "GOLD-002 and GOLD-005 are too similar",
        ),
    ],
)
def test_mistake_across_questions_is_found(
    sets: QuestionSets,
    question_id: str,
    changes: dict[str, Any],
    check: Callable[[QuestionSets], list[str]],
    expected: str,
) -> None:
    assert expected in "\n".join(check(with_question(sets, question_id, **changes)))


def test_half_a_restricted_name_is_recognized(sets: QuestionSets) -> None:
    question = "Is Lanternfish a project, and is Brightwall bigger than Brightwell Foods?"
    assert restricted_words(sets, "support", question) == ["Brightwall", "Lanternfish"]
    # Managers see all customers, so only the project stays secret.
    assert restricted_words(sets, "manager", question) == ["Lanternfish"]


@pytest.mark.parametrize(
    "calculation",
    [
        Calculation(name="guess", period="2026-Q1"),
        Calculation(name="billed"),
        Calculation(name="billed", customer="Nobody", period="2026-Q1"),
        Calculation(name="order_price", order="LF-1"),
        Calculation(name="order_delivery_date", order="LF-104991"),
        Calculation(name="top_customer", period="2030-01"),
        Calculation(name="late_share", period="2030-01"),
        Calculation(name="average_price", period="2030-01"),
    ],
)
def test_unclear_calculation_is_refused(sets: QuestionSets, calculation: Calculation) -> None:
    with pytest.raises(CalculationError):
        run(calculation, sets.larkfield.orders)


def test_tie_has_no_single_answer(sets: QuestionSets) -> None:
    orders = sets.larkfield.orders
    first = next(o for o in orders.orders if o.status == "delivered")
    twin = replace(first, id=9999, ordered_at=first.ordered_at + timedelta(days=62))
    calculation = Calculation(name="busiest_month", period=f"{first.ordered_at.year}-H2")
    with pytest.raises(CalculationError, match="no single highest"):
        run(calculation, replace(orders, orders=(first, twin)))


@pytest.mark.parametrize(
    ("period", "first", "last"),
    [
        ("2026-02", "2026-02-01", "2026-02-28"),
        ("2026-Q3", "2026-07-01", "2026-09-30"),
        ("2025-H2", "2025-07-01", "2025-12-31"),
    ],
)
def test_period_covers_whole_months(period: str, first: str, last: str) -> None:
    assert tuple(day.isoformat() for day in period_days(period)) == (first, last)


def test_similarity_ignores_names_and_numbers() -> None:
    questions = {
        "a": "How much did Larchmere Books pay in 2025?",
        "b": "How much did Thornbury Tile pay in 2026?",
        "c": "Who runs the warehouse?",
    }
    pairs = similar_questions(questions, ["Larchmere Books", "Thornbury Tile"])
    assert pairs[0] == (1.0, "a", "b")
    assert shared_words("Who runs the warehouses?", "The warehouse is run by Ann.") == 1.0


def _files_of_copilot() -> Iterator[Path]:
    for path in Path(copilot.__file__).parent.rglob("*"):
        if path.is_file() and path.suffix != ".pyc":
            yield path


def test_copilot_cannot_reach_the_questions(sets: QuestionSets) -> None:
    ids = {q.id for group in sets.questions.values() for q in group}
    ids |= {a.id for group in sets.leaks.values() for a in group} | sets.facts.keys()
    for path in _files_of_copilot():
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(?:import|from) (?:evaluation|larkfield)\b", text, re.MULTILINE)
        assert not ids & set(re.findall(r"\b[A-Z]{3,4}-\d{3}\b", text))

    # Not installed, so an import only works from the backend folder of a source checkout.
    command = [sys.executable, "-I", "-c", "import copilot, evaluation"]
    result = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
    assert "No module named 'evaluation'" in result.stderr
    # The image gets the source folder and nothing else.
    dockerfile = (BACKEND / "Dockerfile").read_text(encoding="utf-8")
    copied = re.findall(r"^COPY (?!--from)(.+)$", dockerfile, re.MULTILINE)
    assert set(copied) == {"pyproject.toml uv.lock ./", "src ./src"}
