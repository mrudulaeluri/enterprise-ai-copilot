"""Tests for Larkfield's documents and for the rules that check them."""

import shutil
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

import larkfield
from copilot.permissions import Permissions, load_permissions
from larkfield.company import CompanyData, load_company_data
from larkfield.content import Content, ContentError, Document, RenderedText, Renderer
from larkfield.content_checks import (
    check_content,
    older_documents,
    similar_documents,
)
from larkfield.documents import load_documents
from larkfield.order_figures import order_figures
from larkfield.orders import OrderData, generate

DAY = date(2026, 12, 1)
PERMISSIONS = load_permissions()


@pytest.fixture(scope="module")
def data() -> CompanyData:
    return load_company_data()


@pytest.fixture(scope="module")
def orders(data: CompanyData) -> OrderData:
    return generate(data)


@pytest.fixture(scope="module")
def documents(data: CompanyData, orders: OrderData) -> tuple[Document, ...]:
    return load_documents(data, orders)


def document(data: CompanyData, body: str, label: str = "general", day: date = DAY) -> Document:
    """A document with one section, for checks that need nothing else."""
    return Document(
        id="DOC-GEN-900",
        title="A test",
        type="memo",
        folder="Tests",
        label=label,
        author="Kenji Albright",
        created=day,
        updated=day,
        superseded_by=None,
        content=Renderer(data).render(f"## Section\n\n{body}\n", day),
    )


def problems_with(
    data: CompanyData,
    orders: OrderData,
    *documents: Document,
    permissions: Permissions = PERMISSIONS,
) -> str:
    return "\n".join(check_content(Content(documents, (), ()), data, orders, permissions))


def test_documents_follow_every_rule(
    documents: tuple[Document, ...], data: CompanyData, orders: OrderData
) -> None:
    assert check_content(Content(documents, (), ()), data, orders, PERMISSIONS) == []


def test_two_runs_are_identical(
    documents: tuple[Document, ...], data: CompanyData, orders: OrderData
) -> None:
    assert load_documents(data, orders) == documents


def test_text_contains_the_value_that_was_true_on_its_date(data: CompanyData) -> None:
    """Standard freight took 5 days until July 1, 2025, and takes 4 days since."""
    template = "## Promise\n\nIt takes {{OPE-002}}."
    old = Renderer(data).render(template, date(2025, 6, 30))
    new = Renderer(data).render(template, date(2025, 7, 1))

    assert old.text.endswith("It takes 5 days.")
    assert new.text.endswith("It takes 4 days.")
    assert (old.facts[0].state, new.facts[0].state) == ("earlier", "current")
    assert new.facts[0].section == "Promise"
    assert new.text[new.facts[0].start :] == "4 days."


@pytest.mark.parametrize(
    "template",
    [
        "{{OPE-999}}",  # no such fact
        "{{OPE-001:7}}",  # no such accepted form
        "{{OPE-001:before}}",  # it never had another value
        "{{orders:2030-01.billed}}",  # no such month
        "{{ OPE-001 }}",  # not a placeholder, and nobody should read it
        "[[city]]",
    ],
)
def test_wrong_placeholder_is_refused(data: CompanyData, template: str) -> None:
    with pytest.raises(ContentError):
        Renderer(data).render(template, DAY)


@pytest.mark.parametrize(
    ("body", "label", "day", "expected"),
    [
        ("The bank rate is {{FIN-018}}.", "general", DAY, "'6.85%' reveals FIN-018 (finance)"),
        ("The bank rate was 7.35 percent.", "support", DAY, "'7.35 percent' reveals FIN-018"),
        ("We spoke with Haverlock Grocers.", "operations", DAY, "names the key account"),
        ("Every trip has at least 37 stops.", "general", DAY, "the number '37' comes from no"),
        ("Bring seven copies.", "general", DAY, "the number 'seven' comes from no fact"),
        ("Orders are kept in Switchyard.", "general", DAY, "'Switchyard' was typed instead of"),
        ("Employees get a gym.", "general", DAY, "mentions 'gym'"),
        ("The fee is {{OPE-004:before}}.", "general", DAY, "value of OPE-004 reads as current"),
        ("Toledo has {{OPE-035}}.", "general", date(2026, 1, 5), "OPE-035 was not known"),
        ("Allow {{OPE-002}}.", "general", date(2025, 1, 5), "no newer document corrects OPE-002"),
        ("Write to someone@mail.com.", "general", DAY, "mail.com is not an .example address"),
        ("Call 614-867-5309.", "general", DAY, "614-867-5309 is not a fictional phone number"),
    ],
)
def test_mistake_in_a_text_is_found(
    data: CompanyData, orders: OrderData, body: str, label: str, day: date, expected: str
) -> None:
    assert expected in problems_with(data, orders, document(data, body, label, day))


def test_harmless_numbers_are_allowed(data: CompanyData, orders: OrderData) -> None:
    body = "1. Look at the plan of March 3, 2026.\n1. It is for May 2026 and for 2027."
    assert "comes from no fact" not in problems_with(data, orders, document(data, body))


def test_mistakes_around_a_text_are_found(data: CompanyData, orders: OrderData) -> None:
    good = document(data, "Nothing special.")
    cases = {
        "'Copper Finch' reveals SEC-005": replace(good, title="About Copper Finch"),
        "Jane Doe is not an employee": replace(good, author="Jane Doe"),
        "the dates are not in order": replace(good, created=date(2026, 12, 2)),
        "there is no label 'secret'": replace(good, label="secret"),
        "superseded by something that is not newer": replace(good, superseded_by="DOC-GEN-001"),
    }
    for expected, broken in cases.items():
        assert expected in problems_with(data, orders, broken)


def test_wrong_record_is_found(data: CompanyData, orders: OrderData) -> None:
    good = document(data, "It takes {{OPE-002}}.")
    reference = good.content.facts[0]
    for wrong, expected in (
        (replace(reference, fact_id="OPE-005"), "'4 days' is not a value of OPE-005"),
        (replace(reference, section="Another"), "does not contain OPE-002"),
        (replace(reference, state="earlier"), "OPE-002 is not correct on"),
    ):
        broken = replace(good, content=replace(good.content, facts=(wrong,)))
        assert expected in problems_with(data, orders, broken)


def test_order_figure_has_to_match_the_orders(data: CompanyData, orders: OrderData) -> None:
    text = "## Section\n\nWe billed {{orders:2026-05.billed}}.\n"
    good = Renderer(data, order_figures(orders)).render(text, DAY)
    wrong = Renderer(data, {"2026-05.billed": "$1"}).render(text, DAY)

    def problems(label: str, content: RenderedText) -> str:
        return problems_with(data, orders, replace(document(data, "", label), content=content))

    assert "2026-05.billed" not in problems("finance", good)
    assert "2026-05.billed is $" in problems("finance", wrong)
    assert "only finance documents quote order figures" in problems("people", good)


def test_repetition_is_found(data: CompanyData, orders: OrderData) -> None:
    text = "Please bring your own gloves, since the box by the door has been empty for weeks."
    copies = [replace(document(data, text), id=f"DOC-GEN-90{n}") for n in range(4)]
    problems = problems_with(data, orders, *copies)
    assert "a paragraph is in 4 documents" in problems
    assert "DOC-GEN-900 and DOC-GEN-901 are too similar: 1.00" in problems


def test_older_documents_are_corrected_by_newer_ones(documents: tuple[Document, ...]) -> None:
    content = Content(documents, (), ())
    older = older_documents(content)
    assert len(older) >= 25
    by_id = {item.id: item for item in documents}
    for item in older:
        if item.superseded_by:
            assert by_id[item.superseded_by].updated > item.updated


def test_similarity_ignores_the_values_of_facts(data: CompanyData) -> None:
    first = document(data, "The support line is open from {{GEN-029}} on every working day.")
    second = replace(
        document(data, "The support line is open from {{GEN-027}} on every working day."),
        id="DOC-GEN-901",
    )
    assert similar_documents(Content((first, second), (), ()))[0][0] == 1.0


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("label: general", "label: finance", "labeled finance but stored under general"),
        ("---\nid:", "id:", "the front matter is missing"),
        ("type: policy", "type: policy\nstatus: superseded", "do not fit together"),
    ],
)
def test_broken_file_is_refused(
    tmp_path: Path, data: CompanyData, orders: OrderData, old: str, new: str, expected: str
) -> None:
    folder = tmp_path / "data"
    shutil.copytree(Path(larkfield.__file__).parent / "data", folder)
    path = folder / "documents" / "general" / "travel-policy.md"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(ContentError, match=expected):
        load_documents(data, orders, folder)
