"""Tests for the permission rules, their loader and the documentation made from them."""

from importlib import resources
from pathlib import Path

import pytest
from pydantic import ValidationError
from yaml import YAMLError

from copilot.permissions import (
    Permissions,
    UnknownLabelError,
    UnknownRoleError,
    label_table,
    load_permissions,
    order_table,
    parse_permissions,
)
from larkfield.company import load_company_data

DOCUMENT = Path(__file__).parents[2] / "docs" / "permissions.md"
RULES = resources.files("copilot").joinpath("permissions.yaml").read_text(encoding="utf-8")

EVERYONE = {"intern", "support", "manager", "admin"}
EXPECTED_READERS = {
    "general": EVERYONE,
    "operations": EVERYONE,
    "support": {"support", "manager"},
    "finance": {"manager"},
    "people": {"manager"},
    "security": {"admin"},
    "executive": set(),
}


@pytest.fixture(scope="module")
def permissions() -> Permissions:
    return load_permissions()


@pytest.mark.parametrize("role", sorted(EVERYONE))
@pytest.mark.parametrize("label", EXPECTED_READERS)
def test_every_role_and_label(permissions: Permissions, role: str, label: str) -> None:
    expected = role in EXPECTED_READERS[label]

    assert permissions.can_read(role, label) is expected
    assert (label in permissions.readable_labels(role)) is expected


def test_there_are_no_other_roles_or_labels(permissions: Permissions) -> None:
    assert set(permissions.roles) == EVERYONE
    assert set(permissions.labels) == set(EXPECTED_READERS)


@pytest.mark.parametrize(
    ("role", "tiers", "can_read_cost"),
    [
        ("intern", (), False),
        ("support", ("standard",), False),
        ("manager", ("standard", "key"), True),
        ("admin", (), False),
    ],
)
def test_order_data_rules(
    permissions: Permissions, role: str, tiers: tuple[str, ...], can_read_cost: bool
) -> None:
    access = permissions.order_access(role)

    assert access.customer_tiers == tiers
    assert access.can_read_cost is can_read_cost


@pytest.mark.parametrize("role", ["", "Manager", "managr", "root"])
def test_unknown_role_is_an_error(permissions: Permissions, role: str) -> None:
    with pytest.raises(UnknownRoleError):
        permissions.can_read(role, "general")
    with pytest.raises(UnknownRoleError):
        permissions.readable_labels(role)
    with pytest.raises(UnknownRoleError):
        permissions.order_access(role)


@pytest.mark.parametrize("label", ["", "General", "finence"])
def test_unknown_label_is_an_error(permissions: Permissions, label: str) -> None:
    with pytest.raises(UnknownLabelError):
        permissions.can_read("manager", label)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("  executive: []\n", "", "missing ['executive']"),
        ("  finance: [manager]", "  finence: [manager]", "unknown ['finence']"),
        ("  finance: [manager]", "  finance: [managr]", "unknown roles ['managr']"),
        ("  finance: [manager]", "  finance: [manager, manager]", "repeated entries: manager"),
        ("  people: [manager]", "  finance: [admin]", "duplicate key 'finance'"),
        ("  finance: [manager]", "  finance:", "readers.finance"),
        ("admin]\n\nlabels", "admin, admin]\n\nlabels", "repeated entries: admin"),
        ("admin]\n\nlabels", "admin, auditor]\n\nlabels", "missing ['auditor']"),
        ("  intern:\n    customer", "  interns:\n    customer", "unknown ['interns']"),
        ("[standard]", "[standrad]", "order_data.support.customer_tiers"),
        ("can_read_cost: true", "can_read_costs: true", "can_read_costs"),
        ("can_read_cost: true", "can_read_cost: 'yes'", "can_read_cost"),
        ("customer_tiers: [standard, key]", "customer_tiers: []", "sees no rows"),
        ("order_data:", "orders:", "order_data"),
    ],
)
def test_broken_rules_are_rejected(old: str, new: str, message: str) -> None:
    assert old in RULES

    with pytest.raises((ValidationError, YAMLError)) as exc_info:
        parse_permissions(RULES.replace(old, new, 1))

    assert message in str(exc_info.value)


def test_document_shows_the_current_rules(permissions: Permissions) -> None:
    """To update the document, run: uv run python -m copilot.permissions"""
    document = DOCUMENT.read_text(encoding="utf-8")

    assert label_table(permissions) in document
    assert order_table(permissions) in document


def test_document_example_matches_the_rules_and_facts(permissions: Permissions) -> None:
    fact = next(f for f in load_company_data().facts if f.topic == "total revenue in 2025")

    assert fact.statement in DOCUMENT.read_text(encoding="utf-8")
    assert permissions.can_read("manager", fact.label)
    assert not permissions.can_read("intern", fact.label)
