"""Unit tests for what the model is told about the order data, and who gets the passwords."""

from pathlib import Path

import yaml

from copilot.order_data import TABLES, describe_tables, readable_columns
from copilot.permissions import OrderAccess, load_permissions

RULES = load_permissions()


def test_only_the_columns_of_the_role_are_described() -> None:
    support = describe_tables(RULES.order_access("support"))
    manager = describe_tables(RULES.order_access("manager"))

    for hidden in ("cost", "margin", "'key'"):
        assert hidden not in support
        assert hidden in manager
    for table in TABLES:
        for column in readable_columns(table, RULES.order_access("support")):
            assert f"{column.name} ({column.kind}): " in support


def test_cost_needs_the_right_for_it() -> None:
    names = [
        c.name
        for c in readable_columns(
            "orders", OrderAccess(customer_tiers=("key",), can_read_cost=False)
        )
    ]
    assert "price_cents" in names
    assert "cost_cents" not in names


def test_only_the_migrate_job_gets_the_passwords() -> None:
    compose = yaml.safe_load((Path(__file__).parents[2] / "compose.yaml").read_text())
    with_passwords = {
        name
        for name, service in compose["services"].items()
        if any("ORDERS" in key for key in service.get("environment", {}))
    }
    assert with_passwords == {"migrate"}
    assert not [k for k in compose["services"]["api"]["environment"] if "ADMIN" in k]
