# Permissions

The rules live in `backend/src/copilot/permissions.yaml`. The tables below are generated
from that file, and a test fails if they differ. To print them again, run
`uv run python -m copilot.permissions` in `backend`.

These rules are not enforced anywhere yet.

## Who may read which text

Every piece of text has one access label.

| Label | intern | support | manager | admin |
| --- | --- | --- | --- | --- |
| general | yes | yes | yes | yes |
| operations | yes | yes | yes | yes |
| support | no | yes | yes | no |
| finance | no | no | yes | no |
| people | no | no | yes | no |
| security | no | no | no | yes |
| executive | no | no | no | no |

- **Admin** is an IT administrator, not a user who sees everything.
- **Executive** text is closed to all four roles.
- Anything that is not listed is denied. An unknown role or label is an error.

## Who may read which order data

| Role | Rows of customer tiers | Internal cost |
| --- | --- | --- |
| intern | none | no |
| support | standard | no |
| manager | standard, key | yes |
| admin | none | no |

A role sees the customers of the listed tiers, with their orders and refunds. The
internal cost is one column of an order, so the support role sees an order without it.

## Example: one question, two answers

An intern and a manager both ask: "What was our revenue in 2025?"

The answer is in a fact with the label `finance`:

> Total revenue for fiscal year 2025 was $31.46 million.

| | Intern | Manager |
| --- | --- | --- |
| May read | general, operations | general, operations, support, finance, people |
| The fact is passed to the model | no | yes |
| Expected answer | It has no information about this. | $31.46 million |

The filter runs before the model sees any text. The model cannot reveal the number to
the intern, because it never receives it.
