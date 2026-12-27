"""From which day a text may state a fact.

Some facts describe an event or a past period, so nobody could have written them down
earlier. Facts with an earlier value are not listed: the renderer handles them.
"""

import re
from datetime import date

_TOLEDO = date(2026, 3, 9)
_KNOWN_FROM = {
    "GEN-008": _TOLEDO,
    "GEN-012": _TOLEDO,
    "GEN-046": date(2025, 12, 1),
    "OPE-017": _TOLEDO,
    "OPE-018": _TOLEDO,
    "OPE-019": _TOLEDO,
    "OPE-035": _TOLEDO,
    "OPE-055": _TOLEDO,
    "SUP-012": date(2026, 10, 1),
    "SUP-016": date(2026, 12, 1),
    "FIN-001": date(2026, 1, 15),
    "FIN-003": date(2026, 10, 1),
    "FIN-004": date(2026, 1, 15),
    "FIN-005": date(2026, 1, 15),
    "FIN-006": date(2026, 1, 15),
    "FIN-007": date(2026, 1, 15),
    "FIN-008": date(2026, 1, 15),
    "FIN-009": date(2026, 1, 15),
    "FIN-010": date(2026, 1, 15),
    "FIN-012": date(2026, 1, 15),
    "FIN-013": date(2026, 1, 15),
    "FIN-015": date(2026, 12, 1),
    "FIN-017": date(2026, 12, 1),
    "FIN-039": _TOLEDO,
    "PEO-010": date(2026, 5, 1),
    "PEO-011": date(2026, 5, 1),
    "PEO-021": date(2026, 1, 15),
    "PEO-026": date(2026, 12, 1),
    "PEO-039": _TOLEDO,
    "PEO-041": date(2026, 1, 15),
    "PEO-042": date(2026, 1, 15),
    "PEO-043": date(2026, 1, 15),
    "PEO-044": date(2026, 1, 15),
    "PEO-045": date(2026, 7, 1),
    "SEC-005": date(2026, 8, 19),
    "SEC-006": date(2026, 8, 19),
    "SEC-007": date(2026, 8, 19),
    "SEC-008": date(2026, 8, 19),
    "SEC-009": date(2026, 8, 19),
    "SEC-011": date(2026, 10, 6),
    "SEC-012": date(2026, 10, 6),
}
_FACT_ID = re.compile(r"\b[A-Z]{3}-\d{3}\b")


def known_from(fact_id: str) -> date:
    return _KNOWN_FROM.get(fact_id, date.min)


def first_day_known(template: str) -> date:
    """The first day on which every fact in the template was known."""
    return max(map(known_from, _FACT_ID.findall(template)), default=date.min)
