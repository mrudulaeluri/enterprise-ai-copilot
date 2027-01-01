"""Run the SQL query of every order question against the real database.

Run with: python -m evaluation.sql_check [data directory]

The expected answer comes from the generated orders. A query that returns something else
means that the question, the query or the database is wrong.
"""

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg import Connection

from copilot.config import MigrationSettings
from evaluation.calculations import run
from evaluation.questions import Question, QuestionSets, load_question_sets


def connect() -> Connection:
    """An admin connection that cannot write. The users of the tools see only their rows."""
    settings = MigrationSettings()
    connection = psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=settings.db_admin_user,
        password=settings.db_admin_password.get_secret_value(),
        connect_timeout=5,
        autocommit=True,
    )
    connection.execute("SET default_transaction_read_only = on")
    connection.execute("SET statement_timeout = '10s'")
    return connection


def order_questions(sets: QuestionSets) -> list[Question]:
    return [q for questions in sets.questions.values() for q in questions if q.calculation]


def check_query(connection: Connection, sets: QuestionSets, question: Question) -> str | None:
    """What is wrong with the query of this question, or None."""
    if question.calculation is None or question.sql is None:
        return f"{question.id}: has no query"
    expected = run(question.calculation, sets.larkfield.orders)
    try:
        rows = connection.execute(question.sql.encode()).fetchall()
    except psycopg.Error as error:
        return f"{question.id}: the query failed: {error}"
    if len(rows) != 1 or len(rows[0]) != 1:
        return f"{question.id}: the query does not return a single value"
    found: object = rows[0][0]
    kind = (int, Decimal) if isinstance(expected, int | Decimal) else (str, date)
    if not isinstance(found, kind) or found != expected:
        return f"{question.id}: the query returns {found}, expected {expected}"
    return None


def main() -> int:
    sets = load_question_sets(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    questions = order_questions(sets)
    with connect() as connection:
        problems = [p for q in questions if (p := check_query(connection, sets, q))]
    for problem in problems:
        print(f"REJECTED: {problem}")
    print(f"{len(questions) - len(problems)} of {len(questions)} SQL queries match")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
