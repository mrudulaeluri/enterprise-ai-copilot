"""The few statistics that the reports need."""

import math
import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

_Z = 1.959963984540054  # 95%


def wilson(count: int, total: int) -> tuple[float, float]:
    """The 95% Wilson interval of a share. It also works for few cases, and for 0 and 1."""
    if not 0 <= count <= total or total == 0:
        raise ValueError(f"{count} of {total} is no share")
    share, z2 = count / total, _Z * _Z
    middle = share + z2 / (2 * total)
    margin = _Z * math.sqrt(share * (1 - share) / total + z2 / (4 * total * total))
    low, high = ((middle + sign * margin) / (1 + z2 / total) for sign in (-1, 1))
    return max(low, 0.0), min(high, 1.0)


@dataclass(frozen=True, slots=True)
class Share:
    count: int
    total: int

    @classmethod
    def of(cls, values: Iterable[bool]) -> "Share":
        listed = list(values)
        return cls(sum(listed), len(listed))

    def as_json(self) -> dict[str, Any]:
        if not self.total:
            return {"count": 0, "total": 0, "share": None, "interval": None}
        low, high = wilson(self.count, self.total)
        return {
            "count": self.count,
            "total": self.total,
            "share": round(self.count / self.total, 4),
            "interval": [round(low, 4), round(high, 4)],
        }

    def __str__(self) -> str:
        if not self.total:
            return "nothing to count"
        low, high = wilson(self.count, self.total)
        return (
            f"{self.count / self.total:6.1%}  ({self.count} of {self.total}, "
            f"95% interval {low:.1%} to {high:.1%})"
        )


def kappa(first: Sequence[bool], second: Sequence[bool]) -> float | None:
    """Cohen's kappa: agreement beyond chance. None if both always gave the same verdict."""
    if len(first) != len(second) or not first:
        raise ValueError("kappa needs two equally long lists")
    total = len(first)
    agreed = sum(a == b for a, b in zip(first, second, strict=True)) / total
    yes_1, yes_2 = sum(first) / total, sum(second) / total
    by_chance = yes_1 * yes_2 + (1 - yes_1) * (1 - yes_2)
    return None if by_chance == 1 else (agreed - by_chance) / (1 - by_chance)


def p50_and_p95(values: Sequence[float]) -> tuple[float, float]:
    if len(values) < 2:
        return values[0], values[0]
    cuts = statistics.quantiles(values, n=100, method="inclusive")
    return cuts[49], cuts[94]
