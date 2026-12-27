"""Tests for the synthetic orders. None of them needs a database."""

from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import pytest

from larkfield import orders as generator
from larkfield import seed
from larkfield.company import CompanyData, load_company_data
from larkfield.orders import OrderData, check_orders, generate


@pytest.fixture(scope="module")
def data() -> CompanyData:
    return load_company_data()


@pytest.fixture(scope="module")
def rows(data: CompanyData) -> OrderData:
    return generate(data)


def test_same_seed_gives_identical_data(data: CompanyData, rows: OrderData) -> None:
    assert generate(data) == rows
    assert generate(data, seed=1) != rows


def test_volumes_and_period(rows: OrderData) -> None:
    assert Counter(customer.tier for customer in rows.customers) == {"standard": 48, "key": 12}
    assert len(rows.orders) == 5000
    assert 380 <= len(rows.refunds) <= 420
    assert rows.orders[0].ordered_at.date() == date(2025, 7, 1)
    assert rows.orders[-1].ordered_at.date() == date(2026, 12, 15)


def test_rows_are_consistent(data: CompanyData, rows: OrderData) -> None:
    assert check_orders(rows, data.company.as_of) == []


def test_edge_cases_exist(data: CompanyData, rows: OrderData) -> None:
    orders = {order.id: order for order in rows.orders}
    approved: dict[int, list[int]] = defaultdict(list)
    for refund in rows.refunds:
        if refund.status == "approved":
            approved[refund.order_id].append(refund.amount_cents)

    assert sum(customer.similar_to is not None for customer in data.customers) >= 6
    assert {order.status for order in rows.orders} == {
        "pending",
        "in_transit",
        "delivered",
        "cancelled",
    }
    assert {refund.status for refund in rows.refunds} == {"pending", "approved", "rejected"}
    assert sum(order.is_late for order in rows.orders) > 100
    assert any(amounts == [orders[key].price_cents] for key, amounts in approved.items())
    assert any(sum(amounts) < orders[key].price_cents for key, amounts in approved.items())
    assert any(
        len(amounts) > 1 and sum(amounts) == orders[key].price_cents
        for key, amounts in approved.items()
    )


def test_marked_customers_have_orders_but_no_refunds(data: CompanyData, rows: OrderData) -> None:
    marked = {customer.name for customer in data.customers if customer.no_refunds}
    ids = {customer.id for customer in rows.customers if customer.name in marked}
    owner = {order.id: order.customer_id for order in rows.orders}

    assert len(ids) == 5
    assert ids <= set(owner.values())
    assert not ids & {owner[refund.order_id] for refund in rows.refunds}


def test_rules_match_the_fact_sheet(data: CompanyData) -> None:
    facts = {fact.topic: fact for fact in data.facts}
    surcharge = facts["fuel surcharge"]

    for service, days in generator.PROMISED_DAYS.items():
        assert facts[f"{service} delivery time"].value == f"{days} days"
    assert surcharge.earlier is not None
    assert float(surcharge.value.rstrip("%")) * 100 == generator.SURCHARGE_BP
    assert float(surcharge.earlier.value.rstrip("%")) * 100 == generator.OLD_SURCHARGE_BP
    assert surcharge.earlier.changed_on == generator.SURCHARGE_CHANGED_ON
    assert facts["refund request window"].value == f"{generator.REFUND_REQUEST_DAYS} days"
    assert facts["refund decision time"].value == f"{generator.REFUND_DECISION_DAYS} days"
    first = generator.FIRST_DAY
    assert facts["order system start date"].value == f"{first:%B} {first.day}, {first.year}"


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda order: {"price_cents": order.price_cents + 1}, "the price does not add up"),
        (lambda order: {"price_cents": 1}, "approved refunds exceed the price"),
        (
            lambda order: {"ordered_at": order.ordered_at + timedelta(days=90)},
            "the dates are not in a sensible order",
        ),
    ],
)
def test_broken_rows_are_detected(
    data: CompanyData, rows: OrderData, change: Any, problem: str
) -> None:
    refunded = next(refund.order_id for refund in rows.refunds if refund.status == "approved")
    orders = tuple(
        replace(order, **change(order)) if order.id == refunded else order for order in rows.orders
    )

    problems = check_orders(replace(rows, orders=orders), data.company.as_of)

    assert any(problem in text for text in problems)


def test_seed_refuses_to_run_in_production(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(**_: object) -> None:
        pytest.fail("the seed command connected to the database")

    monkeypatch.setattr("psycopg.connect", fail)
    monkeypatch.setenv("COPILOT_ENVIRONMENT", "production")
    monkeypatch.setenv("COPILOT_DB_ADMIN_PASSWORD", "unit-test-admin")

    assert seed.main() == 1
    assert "Refusing to run" in caplog.text
