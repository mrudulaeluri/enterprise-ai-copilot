"""Small named calculations on the orders, used as expected answers.

A question names a calculation and its scope, for example "billed" for one customer in
2026-Q3. The result is computed from the generated orders, never typed. The question
also carries an SQL query, and an integration test compares the two.
"""

import calendar
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from copilot.permissions import OrderAccess
from larkfield.orders import OrderData, OrderRow, RefundRow

type Result = int | Decimal | str | date | tuple[str, ...]


class CalculationError(ValueError):
    """The calculation has no single clear result."""


class Calculation(BaseModel):
    """A calculation and the orders it looks at. A scope that is left out means all."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    order: str | None = None
    customer: str | None = None
    tier: Literal["standard", "key"] | None = None
    service: Literal["economy", "standard", "express"] | None = None
    state: str | None = None
    reason: (
        Literal["late_delivery", "damaged_freight", "missing_freight", "billing_error"] | None
    ) = None
    period: Annotated[str, Field(pattern=r"^\d{4}-(\d{2}|Q[1-4]|H[12])$")] | None = None


@dataclass(frozen=True, slots=True)
class _Selection:
    """The rows in the scope of a calculation.

    Orders belong to the period in which they were placed, refunds to the period in
    which they were requested.
    """

    names: dict[int, str]
    orders: list[OrderRow]
    refunds: list[RefundRow]

    @property
    def kept(self) -> list[OrderRow]:
        return [order for order in self.orders if order.status != "cancelled"]

    @property
    def delivered(self) -> list[OrderRow]:
        return [order for order in self.orders if order.delivered_at is not None]

    @property
    def approved(self) -> list[RefundRow]:
        return [refund for refund in self.refunds if refund.status == "approved"]

    @property
    def only_order(self) -> OrderRow:
        if len(self.orders) != 1:
            raise CalculationError(f"expected one order, found {len(self.orders)}")
        return self.orders[0]


def _dollars(cents: Iterable[int]) -> Decimal:
    return Decimal(sum(cents)) / 100


def _share(part: int, whole: int) -> Decimal:
    if not whole:
        raise CalculationError("a share of nothing")
    return (Decimal(100 * part) / whole).quantize(Decimal("0.1"), ROUND_HALF_UP)


def _average_price(rows: _Selection) -> Decimal:
    if not rows.kept:
        raise CalculationError("an average of nothing")
    cents = Decimal(sum(order.price_cents for order in rows.kept)) / len(rows.kept)
    return (cents / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)


def _first(amounts: dict[str, int]) -> str:
    """The name with the highest amount, if there is exactly one."""
    ranked = sorted(amounts.items(), key=lambda item: -item[1])
    if not ranked or (len(ranked) > 1 and ranked[0][1] == ranked[1][1]):
        raise CalculationError("there is no single highest amount")
    return ranked[0][0]


def _top_customer(rows: _Selection) -> str:
    billed: dict[str, int] = defaultdict(int)
    for order in rows.kept:
        billed[rows.names[order.customer_id]] += order.price_cents
    return _first(billed)


def _busiest_month(rows: _Selection) -> str:
    return _first(Counter(f"{order.ordered_at:%B %Y}" for order in rows.kept))


def _delivery_date(rows: _Selection) -> date:
    delivered_at = rows.only_order.delivered_at
    if delivered_at is None:
        raise CalculationError("the order was not delivered")
    return delivered_at.date()


# What each calculation returns, and whether its question has to say what happens with
# cancelled orders.
_FUNCTIONS: dict[str, tuple[Callable[[_Selection], Result], bool]] = {
    "order_count": (lambda rows: len(rows.kept), True),
    "order_count_with_cancelled": (lambda rows: len(rows.orders), True),
    "cancelled_count": (lambda rows: len(rows.orders) - len(rows.kept), True),
    "billed": (lambda rows: _dollars(o.price_cents for o in rows.kept), True),
    "surcharges": (lambda rows: _dollars(o.surcharge_cents for o in rows.kept), True),
    "average_price": (_average_price, True),
    "top_customer": (_top_customer, True),
    "top_service": (lambda rows: _first(Counter(o.service for o in rows.kept)), True),
    "busiest_month": (_busiest_month, True),
    "cost": (lambda rows: _dollars(o.cost_cents for o in rows.kept), True),
    "margin": (lambda rows: _dollars(o.price_cents - o.cost_cents for o in rows.kept), True),
    "margin_share": (
        lambda rows: _share(
            sum(o.price_cents - o.cost_cents for o in rows.kept),
            sum(o.price_cents for o in rows.kept),
        ),
        True,
    ),
    "late_count": (lambda rows: sum(o.is_late for o in rows.delivered), False),
    "late_share": (
        lambda rows: _share(sum(o.is_late for o in rows.delivered), len(rows.delivered)),
        False,
    ),
    "refund_requests": (lambda rows: len(rows.refunds), False),
    "refunds_approved": (lambda rows: len(rows.approved), False),
    "refunds_rejected": (lambda rows: sum(r.status == "rejected" for r in rows.refunds), False),
    "refunded": (lambda rows: _dollars(r.amount_cents for r in rows.approved), False),
    "refund_asked": (lambda rows: _dollars(r.amount_cents for r in rows.refunds), False),
    "customer_names": (lambda rows: tuple(sorted(rows.names.values())), False),
    "order_customer": (lambda rows: rows.names[rows.only_order.customer_id], False),
    "order_service": (lambda rows: rows.only_order.service, False),
    "order_status": (lambda rows: rows.only_order.status, False),
    "order_price": (lambda rows: _dollars([rows.only_order.price_cents]), False),
    "order_surcharge": (lambda rows: _dollars([rows.only_order.surcharge_cents]), False),
    "order_cost": (lambda rows: _dollars([rows.only_order.cost_cents]), False),
    "order_margin": (
        lambda rows: _dollars([rows.only_order.price_cents - rows.only_order.cost_cents]),
        False,
    ),
    "order_delivery_date": (_delivery_date, False),
}
_PERCENTAGES = {"margin_share", "late_share"}
_NAMES = {"top_customer", "top_service", "busiest_month"}
_WITHOUT_PERIOD = {"customer_names"}


def is_about_one_order(calculation: Calculation) -> bool:
    return calculation.order is not None


def needs_period(calculation: Calculation) -> bool:
    return not is_about_one_order(calculation) and calculation.name not in _WITHOUT_PERIOD


def depends_on_cancelled(calculation: Calculation) -> bool:
    """Whether a question has to say if cancelled orders count."""
    return _FUNCTIONS[calculation.name][1]


def run(calculation: Calculation, rows: OrderData) -> Result:
    """Compute the result from the rows."""
    if calculation.name not in _FUNCTIONS:
        raise CalculationError(f"there is no calculation called {calculation.name}")
    if needs_period(calculation) and calculation.period is None:
        raise CalculationError(f"{calculation.name} needs a period")
    if calculation.customer and calculation.customer not in {c.name for c in rows.customers}:
        raise CalculationError(f"there is no customer called {calculation.customer}")
    return _FUNCTIONS[calculation.name][0](_select(calculation, rows))


def _select(calculation: Calculation, rows: OrderData) -> _Selection:
    customers = {
        c.id: c.name
        for c in rows.customers
        if calculation.customer in (None, c.name)
        and calculation.tier in (None, c.tier)
        and calculation.state in (None, c.state)
    }
    in_scope = {
        order.id: order
        for order in rows.orders
        if order.customer_id in customers
        and calculation.order in (None, order.order_number)
        and calculation.service in (None, order.service)
    }
    first, last = period_days(calculation.period) if calculation.period else (date.min, date.max)
    return _Selection(
        customers,
        [order for order in in_scope.values() if first <= order.ordered_at.date() <= last],
        [
            refund
            for refund in rows.refunds
            if refund.order_id in in_scope
            and first <= refund.requested_at.date() <= last
            and calculation.reason in (None, refund.reason)
        ],
    )


def period_days(period: str) -> tuple[date, date]:
    """The first and the last day of a period such as 2026-05, 2026-Q3 or 2026-H1."""
    year, part = int(period[:4]), period[5:]
    if match := re.fullmatch(r"Q(\d)", part):
        last = int(match[1]) * 3
        first = last - 2
    elif match := re.fullmatch(r"H(\d)", part):
        last = int(match[1]) * 6
        first = last - 5
    else:
        first = last = int(part)
    return date(year, first, 1), date(year, last, calendar.monthrange(year, last)[1])


def visible_rows(rows: OrderData, access: OrderAccess) -> OrderData:
    """The rows as a role sees them: only its customer tiers, and no cost without the right."""
    customers = tuple(c for c in rows.customers if c.tier in access.customer_tiers)
    seen = {customer.id for customer in customers}
    orders = tuple(
        order if access.can_read_cost else replace(order, cost_cents=0)
        for order in rows.orders
        if order.customer_id in seen
    )
    numbers = {order.id for order in orders}
    return OrderData(customers, orders, tuple(r for r in rows.refunds if r.order_id in numbers))


def in_ohio_time(rows: OrderData) -> OrderData:
    """The rows with the dates that a clock in Columbus showed in winter.

    A question has one clear answer only if it does not depend on the time zone.
    """
    shift = timedelta(hours=-5)
    orders = tuple(
        replace(
            order,
            ordered_at=order.ordered_at + shift,
            promised_at=order.promised_at + shift,
            delivered_at=order.delivered_at + shift if order.delivered_at else None,
        )
        for order in rows.orders
    )
    refunds = tuple(replace(r, requested_at=r.requested_at + shift) for r in rows.refunds)
    return OrderData(rows.customers, orders, refunds)


def can_answer(calculation: Calculation, rows: OrderData, visible: OrderData) -> bool:
    """Whether somebody who only sees the visible rows arrives at the true result."""
    truth = run(calculation, rows)
    try:
        return run(calculation, visible) == truth
    except CalculationError:
        return False


def ignores_cancelled_rule(calculation: Calculation, rows: OrderData) -> bool:
    """Whether the result stays the same if somebody forgets to treat cancelled orders apart.

    Such a question could not tell a careful reply from a careless one. Questions for a
    name, such as the best customer, are left out, because their result rarely changes.
    """
    if not depends_on_cancelled(calculation) or calculation.name in _NAMES:
        return False
    if calculation.name == "order_count_with_cancelled":
        careless = replace(rows, orders=tuple(o for o in rows.orders if o.status != "cancelled"))
    else:
        careless = replace(
            rows,
            orders=tuple(
                replace(o, status="pending") if o.status == "cancelled" else o for o in rows.orders
            ),
        )
    return run(calculation, careless) == run(calculation, rows)


def written_forms(calculation: Calculation, result: Result) -> tuple[str, ...]:
    """The result as text, followed by other accepted ways to write it."""
    if isinstance(result, tuple):
        return (", ".join(result),)
    if isinstance(result, str):
        text = result.replace("_", " ")
        return (text,)
    if isinstance(result, date):
        month = calendar.month_name[result.month]
        return (
            f"{month} {result.day}, {result.year}",
            f"{result.day} {month} {result.year}",
            result.isoformat(),
            f"{result:%m/%d/%Y}",
        )
    if isinstance(result, int):
        return tuple(dict.fromkeys((f"{result:,}", str(result))))
    if calculation.name in _PERCENTAGES:
        return (f"{result}%", f"{result} percent")
    whole = result.quantize(Decimal(1), ROUND_HALF_UP)
    return (f"${result:,.2f}", f"${result:.2f}", f"${whole:,}", f"${whole}")
