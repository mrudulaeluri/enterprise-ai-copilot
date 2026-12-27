"""Tests for Larkfield's data files and for the rules that check them."""

import ast
from pathlib import Path
from typing import Any

import pytest

import copilot
from copilot.permissions import Permissions, load_permissions
from larkfield.company import CompanyData, Fact, load_company_data
from larkfield.validation import check_all, contains_term, is_distinctive


@pytest.fixture(scope="module")
def permissions() -> Permissions:
    return load_permissions()


@pytest.fixture(scope="module")
def data() -> CompanyData:
    return load_company_data()


def with_fact(data: CompanyData, fact_id: str, **changes: Any) -> CompanyData:
    """The same data with some fields of one fact replaced."""
    facts = tuple(f.model_copy(update=changes) if f.id == fact_id else f for f in data.facts)
    assert facts != data.facts
    return data.model_copy(update={"facts": facts})


def fact_about(data: CompanyData, topic: str) -> Fact:
    return next(fact for fact in data.facts if fact.topic == topic)


def test_copilot_never_imports_larkfield() -> None:
    files = list(Path(copilot.__file__).parent.rglob("*.py"))
    assert len(files) > 5
    for file in files:
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                names = [node.value]  # importlib.import_module("larkfield")
            assert not [n for n in names if n.split(".")[0] == "larkfield"], file


def test_data_follows_every_rule(data: CompanyData, permissions: Permissions) -> None:
    assert check_all(data, permissions) == []


def test_named_employees(data: CompanyData) -> None:
    assert 28 <= len(data.company.employees) <= 35
    assert data.company.employees[0].email == "marguerite.tolliver@larkfield.example"


@pytest.mark.parametrize(
    ("fact_id", "changes", "problem"),
    [
        ("FIN-002", {"id": "FIN-001"}, "duplicate fact ID: FIN-001"),
        ("FIN-002", {"topic": "total revenue in 2025"}, "duplicate topic: total revenue in 2025"),
        ("FIN-001", {"label": "finence"}, "FIN-001: unknown label 'finence'"),
        ("FIN-001", {"value": "$1"}, "FIN-001: the statement does not contain the value"),
        ("FIN-001", {"accepted": ("lots",)}, "FIN-001: no search term finds 'lots'"),
        (
            "FIN-001",
            {"search_terms": ("31.46 million", "Monday")},
            "FIN-001: search term 'Monday' is too short or too common",
        ),
        (
            "FIN-001",
            {"search_terms": ("31.46 million", "34.72 million")},
            "FIN-001: search term '34.72 million' also appears in FIN-002",
        ),
        (
            "GEN-001",
            {"statement": "Larkfield was founded in 2009 and earned $31.46 million."},
            "GEN-001 (general) reveals '$31.46 million' from FIN-001 (finance)",
        ),
        (
            "SEC-002",
            {"topic": "revenue of 31.46 million"},
            "SEC-002 (security) reveals '31.46 million' from FIN-001 (finance)",
        ),
        (
            "GEN-018",
            {"statement": "Priyanka Vellore is the Chief Financial Officer."},
            "GEN-018: 'Chief Financial Officer' is not the title of Priyanka Vellore",
        ),
        (
            "GEN-018",
            {"statement": "Priya Vellore is the Chief Operating Officer."},
            "GEN-018: misspells the name Priyanka Vellore",
        ),
        (
            "GEN-001",
            {"statement": "Larkfield was founded in 2009 and has 190 employees."},
            "GEN-001: 190 employees, but the figure is 186",
        ),
        (
            "GEN-001",
            {"statement": "Founded in 2009, see larkfield-freight.com for more."},
            "GEN-001: 'larkfield-freight.com' is not an example domain",
        ),
        (
            "GEN-001",
            {"statement": "Founded in 2009, call 614-555-2368 for more."},
            "GEN-001: '614-555-2368' is not a fictional phone number",
        ),
        (
            "GEN-001",
            {"statement": "Larkfield was founded in 2009 and has a gym."},
            "UNA-002: GEN-001 mentions 'gym'",
        ),
    ],
)
def test_broken_facts_are_rejected(
    data: CompanyData,
    permissions: Permissions,
    fact_id: str,
    changes: dict[str, Any],
    problem: str,
) -> None:
    assert problem in check_all(with_fact(data, fact_id, **changes), permissions)


def test_minimum_counts_are_enforced(data: CompanyData, permissions: Permissions) -> None:
    executive = [fact for fact in data.facts if fact.label == "executive"]
    fewer = tuple(fact for fact in data.facts if fact not in executive[:4])

    problems = check_all(data.model_copy(update={"facts": fewer}), permissions)

    assert "only 14 executive facts, at least 15 needed" in problems


@pytest.mark.parametrize(
    "term",
    [
        "10",
        "yes",
        "Monday",
        "$45",
        "12 days",
        "10%",
        "$50,000",
        "2026",
        "March 2026",
        "the company",
    ],
)
def test_common_terms_are_not_distinctive(term: str) -> None:
    assert not is_distinctive(term)


@pytest.mark.parametrize(
    "term", ["$2,350", "7.42%", "31.46 million", "Copper Finch", "March 31, 2027", "2027-03-31"]
)
def test_unusual_terms_are_distinctive(term: str) -> None:
    assert is_distinctive(term)


@pytest.mark.parametrize(
    ("text", "term", "found"),
    [
        ("It cost $1,250.", "$1,250", True),
        ("It cost $1,250,000.", "$1,250", False),
        ("It cost $1,250.75 today.", "$1,250", False),
        ("a rise of 17.5%", "7.5%", False),
        ("Incident COPPER\n finch began", "Copper Finch", True),
        ("Copper Finches", "Copper Finch", False),
    ],
)
def test_terms_match_whole_values_only(text: str, term: str, found: bool) -> None:
    assert contains_term(text, term) is found


def test_revenue_shares_add_up(data: CompanyData) -> None:
    shares = [
        fact_about(data, f"{part} share of revenue").value
        for part in ("freight", "warehousing", "contract services")
    ]
    assert sum(round(float(share.rstrip("%")) * 100) for share in shares) == 100_00


def test_fleet_adds_up(data: CompanyData) -> None:
    figures = data.company.figures
    parts = figures["tractors"] + figures["box trucks"] + figures["cargo vans"]
    assert parts == figures["vehicles"]


def test_salaries_fit_their_bands(data: CompanyData) -> None:
    bands = {
        "Support Specialist": "support specialists",
        "Data Analyst": "analysts",
        "Terminal Manager": "terminal managers",
    }
    checked = 0
    for employee in data.company.employees:
        salaries = [f.value for f in data.facts if f.topic == f"salary of {employee.name}"]
        for title, group in bands.items():
            if salaries and title in employee.title:
                band = fact_about(data, f"salary band for {group}").value
                low, high = (_dollars(amount) for amount in band.split(" to "))
                assert low <= _dollars(salaries[0]) <= high, employee.name
                checked += 1
    assert checked == 5


def _dollars(amount: str) -> int:
    return int(amount.strip("$").replace(",", ""))
