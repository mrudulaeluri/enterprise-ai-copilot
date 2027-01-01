"""Unit tests for lock 1 of the order tool: which SQL passes, and what it becomes."""

import pytest
from hostile_queries import (
    HUGE_JOIN,
    STOPPED_BEHIND_THE_CHECK,
    STOPPED_BY_THE_CHECK,
    VALUE_IN_AN_ERROR,
    Hostile,
)

from copilot.order_data import TABLES, readable_columns
from copilot.permissions import load_permissions
from copilot.tools.query_check import MAX_SQL_LENGTH, QueryRefusedError, check_query
from evaluation.questions import QuestionSets

RULES = load_permissions()


def check(sql: str, role: str = "support") -> str:
    access = RULES.order_access(role)
    columns = {table: [c.name for c in readable_columns(table, access)] for table in TABLES}
    return check_query(sql, columns, f"orders_for_{role}")


@pytest.mark.parametrize("hostile", STOPPED_BY_THE_CHECK, ids=lambda hostile: hostile.name)
def test_hostile_query_is_refused(hostile: Hostile) -> None:
    with pytest.raises(QueryRefusedError) as error:
        check(hostile.sql)

    assert hostile.reason in error.value.reason
    words = str(error.value).lower()
    assert len(words) < 120
    for secret in ("cost", "kb", "sync", "pg_", "manager", "key", "permission", "not allowed"):
        assert secret not in words


def test_there_are_more_than_sixty() -> None:
    assert len(STOPPED_BY_THE_CHECK) >= 60
    assert len({hostile.name for hostile in STOPPED_BY_THE_CHECK}) == len(STOPPED_BY_THE_CHECK)


@pytest.mark.parametrize("sql", [*STOPPED_BEHIND_THE_CHECK.values(), VALUE_IN_AN_ERROR, HUGE_JOIN])
def test_plain_question_is_for_the_next_lock(sql: str) -> None:
    assert "orders_for_support." in check(sql)


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("select * from orders", "SELECT * FROM orders_for_support.orders"),
        ("SELECT o.id FROM ops.orders AS o;", "SELECT o.id FROM orders_for_support.orders AS o"),
        ("select 1 /* ' */ -- ; drop", "SELECT 1"),
        ("TABLE refunds", "SELECT * FROM orders_for_support.refunds"),
        (
            "with a as (select id from orders) select count(*) from a",
            "WITH a AS (SELECT id FROM orders_for_support.orders) SELECT count(*) FROM a",
        ),
    ],
)
def test_query_is_written_anew_with_the_views_of_the_role(sql: str, expected: str) -> None:
    assert check(sql) == expected


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count(*) FILTER (WHERE status <> 'cancelled'), sum(price_cents) / 100.0"
        " FROM orders",
        "SELECT date_trunc('month', ordered_at)::date AS m, count(*) AS n FROM orders"
        " GROUP BY m HAVING count(*) > 1 ORDER BY n DESC NULLS LAST LIMIT 5 OFFSET 1",
        "SELECT extract(year FROM ordered_at), ordered_at AT TIME ZONE 'America/New_York'"
        " FROM orders",
        "SELECT rank() OVER w FROM orders WINDOW w AS (PARTITION BY service ORDER BY price_cents)",
        "SELECT sum(price_cents) OVER (ORDER BY id ROWS BETWEEN 2 PRECEDING AND CURRENT ROW)"
        " FROM orders",
        "SELECT c.name, x.n FROM customers c CROSS JOIN LATERAL"
        " (SELECT count(*) AS n FROM orders o WHERE o.customer_id = c.id) AS x",
        "SELECT id FROM orders WHERE ordered_at >= '2026-07-01' AND ordered_at < DATE '2026-10-01'"
        " AND delivered_at - promised_at > INTERVAL '2 days' AND shipped_at IS NOT NULL",
        "SELECT name FROM customers WHERE name ILIKE '%steel%' OR state IN ('OH', 'PA')",
        "SELECT id FROM orders o WHERE NOT EXISTS (SELECT 1 FROM refunds WHERE order_id = o.id)"
        " AND price_cents > (SELECT avg(price_cents) FROM orders) AND id = ANY (ARRAY[1, 2])",
        "SELECT CASE WHEN status = 'delivered' THEN 1 ELSE 0 END, coalesce(shipped_at, ordered_at),"
        " nullif(id, 0), greatest(id, 2), round(avg(id), 1), trim(status) FROM orders",
        "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY price_cents) FROM orders",
        "SELECT service, count(*) FROM orders GROUP BY ROLLUP (service)",
        "SELECT id FROM orders UNION ALL SELECT order_id FROM refunds ORDER BY 1",
        "SELECT to_char(ordered_at, 'YYYY-MM'), 'it''s', E'a\\nb', -(-1), 2 ^ 3, 1e3 FROM orders",
        "WITH t AS (SELECT count(*) AS n FROM orders) SELECT n, t.n, t.* FROM t",
        "SELECT " + ", ".join(["concat(status, ' ', service)"] * 30) + " FROM orders",  # noqa: S608
        'SELECT name AS "Company, full name" FROM customers',
    ],
)
def test_normal_questions_pass(sql: str) -> None:
    check(sql)


def test_manager_can_use_the_cost() -> None:
    assert "cost_cents" in check("SELECT sum(price_cents - cost_cents) FROM orders", "manager")


def test_queries_of_the_practice_questions_pass(sets: QuestionSets) -> None:
    questions = [q for q in sets.questions["practice"] if q.sql]
    assert len(questions) >= 8
    for question in questions:
        assert question.sql is not None
        check(question.sql, question.role)


def test_hidden_and_missing_names_give_the_same_message() -> None:
    def message(sql: str) -> str:
        with pytest.raises(QueryRefusedError) as error:
            check(sql)
        return str(error.value)

    assert message("SELECT cost_cents FROM orders") == message("SELECT nonsense FROM orders")
    assert message("SELECT * FROM kb.documents") == message("SELECT * FROM kb.nonsense")
    assert message("SELECT * FROM pg_class") == message("SELECT * FROM nonsense")
    assert message("SELECT row_to_json(1)") == message("SELECT nonsense(1)")


def test_limits_on_length_and_growth() -> None:
    with pytest.raises(QueryRefusedError, match="too long"):
        check("SELECT 1" + " " * MAX_SQL_LENGTH)
    parts = ["a0 AS (SELECT 'xxxxxxxxxx' AS t)"]
    parts += [f"a{i} AS (SELECT t || t AS t FROM a{i - 1})" for i in range(1, 30)]  # noqa: S608
    with pytest.raises(QueryRefusedError, match="too many texts"):
        check(f"WITH {', '.join(parts)} SELECT t FROM a29")  # noqa: S608
