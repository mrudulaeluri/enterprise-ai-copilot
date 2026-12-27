"""Integration tests for the order questions. Start the local stack with "make up" first."""

import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from psycopg import Connection, errors

from evaluation.questions import Question, QuestionSets
from evaluation.sql_check import check_query, connect, order_questions

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def connection() -> Iterator[Connection]:
    with connect() as connection:
        yield connection


def _question(sets: QuestionSets, question_id: str) -> Question:
    return next(q for q in order_questions(sets) if q.id == question_id)


def test_every_query_returns_the_expected_answer(
    sets: QuestionSets, connection: Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    questions = order_questions(sets)
    problems = [p for q in questions if (p := check_query(connection, sets, q))]
    with capsys.disabled():
        print(f"\n{len(questions) - len(problems)} of {len(questions)} SQL queries match")
    assert problems == []
    assert len(questions) >= 33


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (("<> 'cancelled'", "<> 'pending'"), "the query returns"),
        (("ops.orders", "ops.nothing"), "the query failed"),
        (("count(*)", "count(*), 1"), "does not return a single value"),
    ],
)
def test_wrong_query_is_found(
    sets: QuestionSets, connection: Connection, change: tuple[str, str], expected: str
) -> None:
    question = _question(sets, "GOLD-136")
    assert question.sql is not None
    assert change[0] in question.sql
    broken = question.model_copy(update={"sql": question.sql.replace(*change)})
    assert expected in (check_query(connection, sets, broken) or "")


def test_queries_cannot_change_anything(connection: Connection) -> None:
    with pytest.raises(errors.ReadOnlySqlTransaction):
        connection.execute("DELETE FROM ops.refunds")


def test_questions_are_not_in_the_api_container() -> None:
    command = ["docker", "compose", "exec", "-T", "api", "python", "-c", "import evaluation"]
    root = Path(__file__).parents[2]
    result = subprocess.run(command, cwd=root, capture_output=True, text=True, check=False)  # noqa: S603
    assert "No module named 'evaluation'" in result.stderr
