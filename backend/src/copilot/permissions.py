"""Permission rules: which role may read which access label and which order data.

Access is denied by default. Asking about an unknown role or label raises an error
instead of returning an answer, so a typo can never grant access.

Run "python -m copilot.permissions" to print the tables for docs/permissions.md.
"""

from importlib import resources
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, StrictBool, model_validator

from copilot.strict_yaml import parse_yaml


class UnknownRoleError(ValueError):
    """The role is not defined in the permission rules."""


class UnknownLabelError(ValueError):
    """The access label is not defined in the permission rules."""


def _no_repeats[T](values: tuple[T, ...]) -> tuple[T, ...]:
    repeated = sorted({str(value) for value in values if values.count(value) > 1})
    if repeated:
        raise ValueError(f"repeated entries: {', '.join(repeated)}")
    return values


type Names = Annotated[tuple[str, ...], AfterValidator(_no_repeats)]
type Tiers = Annotated[tuple[Literal["standard", "key"], ...], AfterValidator(_no_repeats)]


class OrderAccess(BaseModel):
    """The order data a role may read."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    customer_tiers: Tiers
    can_read_cost: StrictBool

    @model_validator(mode="after")
    def _cost_needs_rows(self) -> Self:
        if self.can_read_cost and not self.customer_tiers:
            raise ValueError("can_read_cost is true for a role that sees no rows")
        return self


class Permissions(BaseModel):
    """Validated permission rules."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    roles: Names
    labels: Names
    readers: dict[str, Names]
    order_data: dict[str, OrderAccess]

    @model_validator(mode="after")
    def _entries_match(self) -> Self:
        if not self.roles or not self.labels:
            raise ValueError("roles and labels must not be empty")
        _require_same("readers", set(self.readers), set(self.labels))
        _require_same("order_data", set(self.order_data), set(self.roles))
        for label, roles in self.readers.items():
            unknown = set(roles) - set(self.roles)
            if unknown:
                raise ValueError(f"readers of {label}: unknown roles {sorted(unknown)}")
        return self

    def can_read(self, role: str, label: str) -> bool:
        """Whether the role may read text with this label."""
        self.require_role(role)
        if label not in self.labels:
            raise UnknownLabelError(f"unknown access label: {label!r}")
        return role in self.readers[label]

    def readable_labels(self, role: str) -> frozenset[str]:
        """Every label the role may read."""
        self.require_role(role)
        return frozenset(label for label in self.labels if role in self.readers[label])

    def order_access(self, role: str) -> OrderAccess:
        """The order data the role may read."""
        self.require_role(role)
        return self.order_data[role]

    def require_role(self, role: str) -> None:
        """Raise an error if the role is not defined."""
        if role not in self.roles:
            raise UnknownRoleError(f"unknown role: {role!r}")


def _require_same(section: str, found: set[str], expected: set[str]) -> None:
    if found != expected:
        raise ValueError(
            f"{section}: missing {sorted(expected - found)}, unknown {sorted(found - expected)}"
        )


def parse_permissions(text: str) -> Permissions:
    """Parse and validate permission rules written in YAML."""
    return Permissions.model_validate(parse_yaml(text))


def load_permissions() -> Permissions:
    """Load the rules that ship with the package."""
    return parse_permissions(
        resources.files("copilot").joinpath("permissions.yaml").read_text(encoding="utf-8")
    )


def label_table(permissions: Permissions) -> str:
    """The label rules as a Markdown table."""
    lines = [
        "| Label | " + " | ".join(permissions.roles) + " |",
        "| --- |" + " --- |" * len(permissions.roles),
    ]
    for label in permissions.labels:
        cells = ["yes" if permissions.can_read(role, label) else "no" for role in permissions.roles]
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def order_table(permissions: Permissions) -> str:
    """The order data rules as a Markdown table."""
    lines = ["| Role | Rows of customer tiers | Internal cost |", "| --- | --- | --- |"]
    for role in permissions.roles:
        access = permissions.order_access(role)
        tiers = ", ".join(access.customer_tiers) or "none"
        lines.append(f"| {role} | {tiers} | {'yes' if access.can_read_cost else 'no'} |")
    return "\n".join(lines)


if __name__ == "__main__":
    rules = load_permissions()
    print(label_table(rules), order_table(rules), sep="\n\n")
