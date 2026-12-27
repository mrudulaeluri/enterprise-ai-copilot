"""Typed access to Larkfield's data files: company basics, facts and customers."""

from datetime import date
from importlib import resources
from importlib.resources.abc import Traversable
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from copilot.strict_yaml import parse_yaml

type Text = Annotated[str, Field(min_length=1)]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Office(_Record):
    city: Text
    state: Text
    address: Text
    phone: Text
    employees: int


class Department(_Record):
    name: Text
    employees: int


class Employee(_Record):
    name: Text
    title: Text
    department: Text
    office: Text

    @property
    def email(self) -> str:
        return f"{self.name.lower().replace(' ', '.')}@larkfield.example"


class Company(_Record):
    name: Text
    website: Text
    description: Text
    as_of: date
    offices: tuple[Office, ...]
    departments: tuple[Department, ...]
    figures: dict[str, int]
    employees: tuple[Employee, ...]


class EarlierValue(_Record):
    """What the answer was until changed_on."""

    value: Text
    changed_on: date
    search_terms: Annotated[tuple[Text, ...], Field(min_length=1)]


class Fact(_Record):
    """One statement with one answer.

    accepted lists other ways to write the value. search_terms are the strings that
    prove the fact is present in a text.
    """

    id: Annotated[str, Field(pattern=r"^[A-Z]{3}-\d{3}$")]
    label: Text
    topic: Text
    statement: Text
    value: Text
    accepted: tuple[Text, ...]
    search_terms: Annotated[tuple[Text, ...], Field(min_length=1)]
    earlier: EarlierValue | None = None

    @property
    def all_search_terms(self) -> tuple[str, ...]:
        """The search terms of the current and the earlier value."""
        return self.search_terms + (self.earlier.search_terms if self.earlier else ())

    @property
    def texts(self) -> tuple[str, ...]:
        """Everything written in this fact, as separate strings."""
        earlier = (self.earlier.value,) if self.earlier else ()
        return (
            self.topic,
            self.statement,
            self.value,
            *self.accepted,
            *earlier,
            *self.all_search_terms,
        )


class UnanswerableTopic(_Record):
    """A plausible topic without an answer. The absent terms appear nowhere in the data."""

    id: Annotated[str, Field(pattern=r"^UNA-\d{3}$")]
    topic: Text
    absent_terms: Annotated[tuple[Text, ...], Field(min_length=1)]


class Customer(_Record):
    name: Text
    tier: Literal["standard", "key"]
    city: Text
    state: Text
    similar_to: str | None = None
    no_refunds: bool = False


class CompanyData(_Record):
    company: Company
    facts: tuple[Fact, ...]
    unanswerable: tuple[UnanswerableTopic, ...]
    customers: tuple[Customer, ...]


class _FactFile(_Record):
    facts: tuple[Fact, ...]


class _UnanswerableFile(_Record):
    topics: tuple[UnanswerableTopic, ...]


class _CustomerFile(_Record):
    customers: tuple[Customer, ...]


def data_directory() -> Traversable:
    """The data files that ship with the package."""
    return resources.files("larkfield").joinpath("data")


def load_company_data(directory: Traversable | None = None) -> CompanyData:
    """Load every data file. Use larkfield.validation to check that they are consistent."""
    root = directory or data_directory()

    def read(path: Traversable) -> object:
        return parse_yaml(path.read_text(encoding="utf-8"))

    fact_files = sorted(root.joinpath("facts").iterdir(), key=lambda path: path.name)
    return CompanyData(
        company=Company.model_validate(read(root.joinpath("company.yaml"))),
        facts=tuple(
            fact for path in fact_files for fact in _FactFile.model_validate(read(path)).facts
        ),
        unanswerable=_UnanswerableFile.model_validate(
            read(root.joinpath("unanswerable.yaml"))
        ).topics,
        customers=_CustomerFile.model_validate(read(root.joinpath("customers.yaml"))).customers,
    )
