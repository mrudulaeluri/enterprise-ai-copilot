"""Repeatable generator for Larkfield's customers, orders and refunds.

The same seed always gives the same data. Delivery times, the fuel surcharge and the
refund deadlines follow the fact sheet, and a test fails if they drift apart.
"""

import random
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta

from larkfield.company import CompanyData

DEFAULT_SEED = 20261215
ORDER_COUNT = 5000

FIRST_DAY = date(2025, 7, 1)
PROMISED_DAYS = {"economy": 7, "standard": 4, "express": 2}
# Surcharge in basis points: the old rate, and the current one from the day it changed.
OLD_SURCHARGE_BP, SURCHARGE_BP = 975, 1150
SURCHARGE_CHANGED_ON = date(2026, 7, 1)
REFUND_REQUEST_DAYS = 30
REFUND_DECISION_DAYS = 7

# How many orders get which kind of refund. Together they make 400 refunds.
_TWO_REFUNDS, _THREE_REFUNDS = 20, 10
_FULL, _PARTIAL, _REJECTED, _PENDING = 50, 190, 60, 30

_FREIGHT_DOLLARS = {"economy": (1900, 9500), "standard": (2400, 12000), "express": (3200, 15000)}
_KEY_ACCOUNT_WEIGHT = 5


@dataclass(frozen=True, slots=True)
class CustomerRow:
    id: int
    name: str
    tier: str
    city: str
    state: str
    contact_email: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class OrderRow:
    id: int
    order_number: str
    customer_id: int
    service: str
    status: str
    freight_cents: int
    surcharge_cents: int
    price_cents: int
    cost_cents: int
    ordered_at: datetime
    promised_at: datetime
    shipped_at: datetime | None
    delivered_at: datetime | None
    cancelled_at: datetime | None

    @property
    def is_late(self) -> bool:
        return self.delivered_at is not None and self.delivered_at > self.promised_at


@dataclass(frozen=True, slots=True)
class RefundRow:
    id: int
    order_id: int
    amount_cents: int
    reason: str
    status: str
    requested_at: datetime
    decided_at: datetime | None


@dataclass(frozen=True, slots=True)
class OrderData:
    customers: tuple[CustomerRow, ...]
    orders: tuple[OrderRow, ...]
    refunds: tuple[RefundRow, ...]


def end_of_data(as_of: date) -> datetime:
    """The last moment of the as-of date. Nothing has happened after it."""
    return datetime.combine(as_of, time(23, 59, 59), UTC)


def surcharge_cents(freight_cents: int, ordered_on: date) -> int:
    rate = SURCHARGE_BP if ordered_on >= SURCHARGE_CHANGED_ON else OLD_SURCHARGE_BP
    return (freight_cents * rate + 5000) // 10000


def generate(data: CompanyData, seed: int = DEFAULT_SEED) -> OrderData:
    """Build all rows. Only the seed and the data files decide the result."""
    rng = random.Random(seed)  # noqa: S311 (repeatable test data, not security)
    end = end_of_data(data.company.as_of)
    customers = _customers(data, rng)
    orders = _orders(customers, end, rng)
    without_refunds = {customer.name for customer in data.customers if customer.no_refunds}
    excluded = {customer.id for customer in customers if customer.name in without_refunds}
    refundable = [
        order
        for order in orders
        if order.status == "delivered" and order.customer_id not in excluded
    ]
    return OrderData(customers, orders, _refunds(refundable, end, rng))


def _customers(data: CompanyData, rng: random.Random) -> tuple[CustomerRow, ...]:
    """The customers in file order. A few standard customers joined after the first day."""
    rows = []
    for number, customer in enumerate(data.customers, start=1):
        joined = FIRST_DAY
        if customer.tier == "standard" and rng.random() < 0.2:
            joined += timedelta(days=rng.randint(30, 300))
        rows.append(
            CustomerRow(
                id=number,
                name=customer.name,
                tier=customer.tier,
                city=customer.city,
                state=customer.state,
                contact_email=f"shipping@{customer.name.lower().replace(' ', '-')}.example",
                created_at=datetime.combine(joined, time(), UTC),
            )
        )
    return tuple(rows)


def _orders(
    customers: tuple[CustomerRow, ...], end: datetime, rng: random.Random
) -> tuple[OrderRow, ...]:
    weights = [_KEY_ACCOUNT_WEIGHT if c.tier == "key" else 1 for c in customers]
    founding = [c for c in customers if c.created_at.date() == FIRST_DAY]

    # The first and the last day always have an order.
    placed = [
        (founding[0], _working_time(FIRST_DAY, rng)),
        (founding[-1], end - timedelta(hours=8)),
    ]
    for customer in rng.choices(customers, weights, k=ORDER_COUNT - len(placed)):
        days = (end.date() - customer.created_at.date()).days
        day = customer.created_at.date() + timedelta(days=rng.randint(0, days))
        placed.append((customer, _working_time(day, rng)))
    placed.sort(key=lambda item: (item[1], item[0].id))

    return tuple(
        _order(number, customer, ordered_at, end, rng)
        for number, (customer, ordered_at) in enumerate(placed, start=1)
    )


def _working_time(day: date, rng: random.Random) -> datetime:
    """A moment between 12:00 and 22:00 UTC, roughly the working day in Ohio."""
    return datetime.combine(day, time(12), UTC) + timedelta(seconds=rng.randint(0, 36000))


def _order(
    number: int, customer: CustomerRow, ordered_at: datetime, end: datetime, rng: random.Random
) -> OrderRow:
    service = rng.choices(list(PROMISED_DAYS), weights=[30, 50, 20])[0]
    low, high = _FREIGHT_DOLLARS[service]
    freight = rng.randint(low * 100, high * 100)
    surcharge = surcharge_cents(freight, ordered_at.date())
    price = freight + surcharge
    promised_at = ordered_at + timedelta(days=PROMISED_DAYS[service])

    status = "pending"
    shipped_at = delivered_at = cancelled_at = None
    if rng.random() < 0.04:
        moment = ordered_at + timedelta(minutes=rng.randint(10, 600))
        if moment <= end:
            status, cancelled_at = "cancelled", moment
    else:
        left_at = ordered_at + timedelta(minutes=rng.randint(180, 1200))
        if rng.random() < 0.08:
            arrival = promised_at + timedelta(minutes=rng.randint(60, 7200))
        else:
            minutes = int((promised_at - left_at) / timedelta(minutes=1))
            arrival = left_at + timedelta(minutes=rng.randint(minutes // 3, minutes))
        if arrival <= end:
            status, shipped_at, delivered_at = "delivered", left_at, arrival
        elif left_at <= end:
            status, shipped_at = "in_transit", left_at

    return OrderRow(
        id=number,
        order_number=f"LF-{100000 + number}",
        customer_id=customer.id,
        service=service,
        status=status,
        freight_cents=freight,
        surcharge_cents=surcharge,
        price_cents=price,
        cost_cents=price * rng.randint(620, 1020) // 1000,
        ordered_at=ordered_at,
        promised_at=promised_at,
        shipped_at=shipped_at,
        delivered_at=delivered_at,
        cancelled_at=cancelled_at,
    )


def _refunds(
    refundable: list[OrderRow], end: datetime, rng: random.Random
) -> tuple[RefundRow, ...]:
    """Refunds for delivered orders, in the order in which they were requested."""
    # Old enough that every request and decision lies in the past.
    settled_before = end - timedelta(days=REFUND_REQUEST_DAYS + REFUND_DECISION_DAYS)
    settled = [order for order in refundable if _delivered_at(order) <= settled_before]
    # Late orders are refunded more often than their share of all orders.
    late = [order for order in settled if order.is_late]
    on_time = [order for order in settled if not order.is_late]
    decided_orders = _TWO_REFUNDS + _THREE_REFUNDS + _FULL + _PARTIAL + _REJECTED
    late_count = min(len(late), decided_orders // 2)
    chosen = rng.sample(late, late_count) + rng.sample(on_time, decided_orders - late_count)
    rng.shuffle(chosen)

    refunds = []
    remaining = iter(chosen)
    for parts, count in ((2, _TWO_REFUNDS), (3, _THREE_REFUNDS)):
        for index in range(count):
            order = next(remaining)
            shares = [rng.randint(100, 300) for _ in range(parts)]
            amounts = [order.price_cents * share // 1000 for share in shares]
            if index < 3:  # these add up to exactly the full price
                amounts[-1] = order.price_cents - sum(amounts[:-1])
            refunds += [_decided(order, amount, "approved", rng) for amount in amounts]
    for _ in range(_FULL):
        order = next(remaining)
        refunds.append(_decided(order, order.price_cents, "approved", rng))
    for status, count in (("approved", _PARTIAL), ("rejected", _REJECTED)):
        for _ in range(count):
            order = next(remaining)
            refunds.append(_decided(order, _part_of_price(order, rng), status, rng))

    recent = [order for order in refundable if order not in chosen]
    recent = [order for order in recent if _delivered_at(order) > end - timedelta(days=21)]
    for order in rng.sample(recent, _PENDING):
        earliest = max(_delivered_at(order), end - timedelta(days=REFUND_DECISION_DAYS - 1))
        seconds = int((end - earliest).total_seconds())
        requested_at = earliest + timedelta(seconds=rng.randint(seconds // 10, seconds))
        amount = _part_of_price(order, rng)
        refunds.append(
            RefundRow(0, order.id, amount, _reason(order, rng), "pending", requested_at, None)
        )

    refunds.sort(key=lambda refund: (refund.requested_at, refund.order_id, refund.amount_cents))
    return tuple(replace(refund, id=number) for number, refund in enumerate(refunds, start=1))


def _decided(order: OrderRow, amount: int, status: str, rng: random.Random) -> RefundRow:
    minutes_to_request = rng.randint(60, REFUND_REQUEST_DAYS * 24 * 60)
    requested_at = _delivered_at(order) + timedelta(minutes=minutes_to_request)
    decided_at = requested_at + timedelta(minutes=rng.randint(120, REFUND_DECISION_DAYS * 24 * 60))
    return RefundRow(0, order.id, amount, _reason(order, rng), status, requested_at, decided_at)


def _part_of_price(order: OrderRow, rng: random.Random) -> int:
    return order.price_cents * rng.randint(50, 600) // 1000


def _reason(order: OrderRow, rng: random.Random) -> str:
    if order.is_late and rng.random() < 0.8:
        return "late_delivery"
    return rng.choice(["damaged_freight", "missing_freight", "billing_error"])


def _delivered_at(order: OrderRow) -> datetime:
    if order.delivered_at is None:
        raise ValueError(f"order {order.order_number} was not delivered")
    return order.delivered_at


def check_orders(rows: OrderData, as_of: date) -> list[str]:
    """Rules across rows, which the constraints of the tables cannot express."""
    end = end_of_data(as_of)
    problems = []
    customers = {customer.id: customer for customer in rows.customers}
    orders = {order.id: order for order in rows.orders}
    approved: dict[int, int] = defaultdict(int)

    for order in rows.orders:
        number = order.order_number
        if order.price_cents != order.freight_cents + order.surcharge_cents:
            problems.append(f"{number}: the price does not add up")
        if order.ordered_at < customers[order.customer_id].created_at:
            problems.append(f"{number}: ordered before the customer existed")
        steps = [order.ordered_at, order.shipped_at, order.delivered_at, order.cancelled_at]
        dates = [step for step in steps if step is not None]
        if dates != sorted(dates) or dates[-1] > end or order.promised_at <= order.ordered_at:
            problems.append(f"{number}: the dates are not in a sensible order")

    for refund in rows.refunds:
        order = orders[refund.order_id]
        if refund.status == "approved":
            approved[order.id] += refund.amount_cents
        if order.delivered_at is None or refund.requested_at < order.delivered_at:
            problems.append(f"refund {refund.id}: requested before the delivery")
        elif refund.requested_at > order.delivered_at + timedelta(days=REFUND_REQUEST_DAYS):
            problems.append(f"refund {refund.id}: requested too late")
        if (refund.decided_at or refund.requested_at) > end:
            problems.append(f"refund {refund.id}: dated after the as-of date")

    problems += [
        f"{orders[order_id].order_number}: approved refunds exceed the price"
        for order_id, amount in approved.items()
        if amount > orders[order_id].price_cents
    ]
    return problems
