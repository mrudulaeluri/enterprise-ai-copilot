"""The tables with order data: which columns a role may read, and what they mean.

The migrate job makes the views and the rights of the database users from this list, and the order
tool its description. So a column that a role may not read is in neither of them.
"""

from dataclasses import dataclass

from copilot.permissions import OrderAccess

SCHEMA = "ops"  # where the tables are


@dataclass(frozen=True, slots=True)
class Column:
    name: str
    kind: str
    meaning: str
    is_cost: bool = False


# A new column of a table is readable for nobody until it is listed here. A test compares them.
TABLES: dict[str, tuple[Column, ...]] = {
    "customers": (
        Column("id", "integer", "key of the customer"),
        Column("name", "text", "full name of the company, unique"),
        Column("tier", "text", "kind of contract: {tiers}"),
        Column("city", "text", "city of the customer"),
        Column("state", "text", "US state, two capital letters such as 'OH'"),
        Column("contact_email", "text", "address for shipping questions"),
        Column("created_at", "timestamptz", "when the customer joined"),
    ),
    "orders": (
        Column("id", "integer", "key of the order, not shown to customers"),
        Column("order_number", "text", "number that customers know, such as 'LF-123456'"),
        Column("customer_id", "integer", "the customer, customers.id"),
        Column("service", "text", "'economy', 'standard' or 'express'"),
        Column("status", "text", "'pending', 'in_transit', 'delivered' or 'cancelled'"),
        Column("freight_cents", "integer", "freight charge"),
        Column("surcharge_cents", "integer", "fuel surcharge"),
        Column("price_cents", "integer", "what the customer pays: freight_cents + surcharge_cents"),
        Column(
            "cost_cents", "integer", "internal cost. The margin is price_cents - cost_cents", True
        ),
        Column("ordered_at", "timestamptz", "when it was placed. An order belongs to this period"),
        Column("promised_at", "timestamptz", "promised delivery. Late: delivered_at > promised_at"),
        Column("shipped_at", "timestamptz", "empty until it has left"),
        Column("delivered_at", "timestamptz", "empty until it is delivered"),
        Column("cancelled_at", "timestamptz", "empty unless it was cancelled"),
    ),
    "refunds": (
        Column("id", "integer", "key of the refund"),
        Column("order_id", "integer", "the order, orders.id. An order can have several refunds"),
        Column("amount_cents", "integer", "amount that was asked for"),
        Column(
            "reason",
            "text",
            "'late_delivery', 'damaged_freight', 'missing_freight' or 'billing_error'",
        ),
        Column(
            "status", "text", "'pending', 'approved' or 'rejected'. Only approved ones are paid"
        ),
        Column("requested_at", "timestamptz", "when it was asked for. It belongs to this period"),
        Column("decided_at", "timestamptz", "empty while it is pending"),
    ),
}


def readable_columns(table: str, access: OrderAccess) -> tuple[Column, ...]:
    return tuple(c for c in TABLES[table] if access.can_read_cost or not c.is_cost)


def user_name(role: str) -> str:
    """The PostgreSQL user that queries orders for this role."""
    return f"copilot_orders_{role}"


def schema_name(role: str) -> str:
    """The schema with the three views of this role."""
    return f"orders_for_{role}"


def describe_tables(access: OrderAccess) -> str:
    """The tables for the model, with only the columns that the role may read."""
    tiers = " or ".join(f"'{tier}'" for tier in access.customer_tiers)
    lines = []
    for table in TABLES:
        lines.append(f"{table}")
        lines += [
            f"  {column.name} ({column.kind}): {column.meaning.format(tiers=tiers)}"
            for column in readable_columns(table, access)
        ]
    return "\n".join(lines)
