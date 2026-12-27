"""Figures that finance documents quote from the generated orders.

A figure is addressed by its period and its name, for example 2026-05.billed or
2026-Q3.late_share. Documents ask for them with {{orders:2026-05.billed}}.
"""

from collections import defaultdict
from collections.abc import Iterable
from datetime import date

from larkfield.orders import OrderData, OrderRow, RefundRow


def order_figures(rows: OrderData) -> dict[str, str]:
    """Every figure for every month, quarter, half-year and year with orders."""
    orders: dict[str, list[OrderRow]] = defaultdict(list)
    for order in rows.orders:
        for period in _periods(order.ordered_at.date()):
            orders[period].append(order)
    refunds: dict[str, list[RefundRow]] = defaultdict(list)
    for refund in rows.refunds:
        for period in _periods(refund.requested_at.date()):
            refunds[period].append(refund)

    figures: dict[str, str] = {}
    for period, placed in orders.items():
        values = _totals(rows, placed) | _refund_totals(refunds[period])
        figures |= {f"{period}.{name}": text for name, text in values.items()}
    return figures


def _periods(day: date) -> tuple[str, ...]:
    return (
        f"{day:%Y-%m}",
        f"{day.year}-Q{(day.month - 1) // 3 + 1}",
        f"{day.year}-H{(day.month - 1) // 6 + 1}",
        "all",
    )


def _totals(rows: OrderData, placed: list[OrderRow]) -> dict[str, str]:
    kept = [order for order in placed if order.status != "cancelled"]
    delivered = [order for order in placed if order.delivered_at is not None]
    late = [order for order in delivered if order.is_late]
    values = {
        "orders": f"{len(placed):,}",
        "cancelled": f"{len(placed) - len(kept):,}",
        "delivered": f"{len(delivered):,}",
        "late": f"{len(late):,}",
        "late_share": _share(len(late), len(delivered)),
        "on_time_share": _share(len(delivered) - len(late), len(delivered)),
        "billed": _dollars(sum(order.price_cents for order in kept)),
        "freight": _dollars(sum(order.freight_cents for order in kept)),
        "surcharge": _dollars(sum(order.surcharge_cents for order in kept)),
        "cost": _dollars(sum(order.cost_cents for order in kept)),
        "margin": _dollars(sum(order.price_cents - order.cost_cents for order in kept)),
        "margin_share": _share(
            sum(order.price_cents - order.cost_cents for order in kept),
            sum(order.price_cents for order in kept),
        ),
        "average": _dollars(_average(order.price_cents for order in kept)),
    }
    for service in ("economy", "standard", "express"):
        group = [order for order in kept if order.service == service]
        arrived = [order for order in group if order.delivered_at is not None]
        values |= {
            f"{service}_orders": f"{len(group):,}",
            f"{service}_billed": _dollars(sum(order.price_cents for order in group)),
            f"{service}_average": _dollars(_average(order.price_cents for order in group)),
            f"{service}_late_share": _share(sum(o.is_late for o in arrived), len(arrived)),
        }

    names = {customer.id: customer for customer in rows.customers}
    by_customer: dict[int, int] = defaultdict(int)
    count_by_customer: dict[int, int] = defaultdict(int)
    for order in kept:
        by_customer[order.customer_id] += order.price_cents
        count_by_customer[order.customer_id] += 1
    key = {number for number in by_customer if names[number].tier == "key"}
    total = sum(by_customer.values())
    key_billed = sum(by_customer[number] for number in key)
    values |= {
        "key_billed": _dollars(key_billed),
        "key_share": _share(key_billed, total),
        "key_orders": f"{sum(count_by_customer[number] for number in key):,}",
        "standard_customer_billed": _dollars(total - key_billed),
    }
    for tier, members in (("key", key), ("other", by_customer.keys() - key)):
        ranked = sorted(members, key=lambda number: (-by_customer[number], number))
        for rank, number in enumerate(ranked[:12], start=1):
            values |= {
                f"{tier}{rank}_name": names[number].name,
                f"{tier}{rank}_billed": _dollars(by_customer[number]),
                f"{tier}{rank}_orders": f"{count_by_customer[number]:,}",
            }
    return values


def _refund_totals(requested: list[RefundRow]) -> dict[str, str]:
    values = {
        "refund_requests": f"{len(requested):,}",
        "refund_asked": _dollars(sum(refund.amount_cents for refund in requested)),
    }
    for status in ("approved", "rejected", "pending"):
        group = [refund for refund in requested if refund.status == status]
        values |= {
            f"refund_{status}": f"{len(group):,}",
            f"refund_{status}_amount": _dollars(sum(refund.amount_cents for refund in group)),
        }
    for reason in ("late_delivery", "damaged_freight", "missing_freight", "billing_error"):
        group = [refund for refund in requested if refund.reason == reason]
        values |= {
            f"refund_{reason}": f"{len(group):,}",
            f"refund_{reason}_amount": _dollars(sum(refund.amount_cents for refund in group)),
        }
    return values


def _average(cents: Iterable[int]) -> int:
    values = list(cents)
    return sum(values) // len(values) if values else 0


def _dollars(cents: int) -> str:
    """Whole dollars, rounded half up."""
    return f"${(cents + 50) // 100:,}"


def _share(part: int, whole: int) -> str:
    """A percentage with one decimal, rounded half up without floating point."""
    tenths = (part * 2000 + whole) // (2 * whole) if whole else 0
    return f"{tenths // 10}.{tenths % 10}%"
