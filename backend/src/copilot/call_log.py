"""A local record of every model call, which also enforces the budgets.

Show the totals with: python -m copilot.call_log

The record is an SQLite file outside the database volume, so "make reset" keeps it. The
highest cost of a call is written down before the call starts, and replaced by the real cost
afterward. Calls that run at the same time therefore count each other, and a call that was
killed halfway stays in the total.
"""

import sqlite3
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from copilot.config import AssistantSettings
from copilot.model_client import ModelReply, ModelRequest, TokenUsage

# Whole billionths of a dollar add up without rounding errors.
_NANO = 1_000_000_000

_TABLE = """
    CREATE TABLE IF NOT EXISTS calls (
        id                 INTEGER PRIMARY KEY,
        started_at         TEXT NOT NULL,
        run_id             TEXT NOT NULL,
        purpose            TEXT NOT NULL,
        model              TEXT NOT NULL,
        thinking           TEXT NOT NULL,
        outcome            TEXT NOT NULL,
        input_tokens       INTEGER NOT NULL DEFAULT 0,
        output_tokens      INTEGER NOT NULL DEFAULT 0,
        cache_read_tokens  INTEGER NOT NULL DEFAULT 0,
        cache_write_tokens INTEGER NOT NULL DEFAULT 0,
        cost_nanodollars   INTEGER NOT NULL,
        duration_ms        INTEGER,
        from_cache         INTEGER NOT NULL
    )
"""


class BudgetError(RuntimeError):
    """The next call could cost more than the budget allows, so it was not made."""


@dataclass(frozen=True, slots=True)
class Budget:
    """The caps in US dollars, for one run and for all runs together."""

    per_run: Decimal
    total: Decimal


@dataclass(frozen=True, slots=True)
class Total:
    day: str
    purpose: str
    model: str
    calls: int
    from_cache: int
    input_tokens: int
    output_tokens: int
    cost: Decimal


class CallLog:
    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._transaction() as connection:
            connection.execute(_TABLE)

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self._path, timeout=30, isolation_level=None)
        try:
            # Takes the write lock at once, so nothing changes between a check and its insert.
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.execute("COMMIT")
        finally:
            connection.close()  # Rolls back what was not committed.

    def reserve(
        self, run_id: str, purpose: str, request: ModelRequest, highest: Decimal, budget: Budget
    ) -> int:
        """Check both caps and note the call. Raises BudgetError if a cap could be passed."""
        with self._transaction() as connection:
            for name, cap, spent in (
                ("run", budget.per_run, _spent(connection, run_id)),
                ("total", budget.total, _spent(connection)),
            ):
                if spent + highest > cap:
                    raise BudgetError(
                        f"stopped before the call: the {name} budget is {dollars(cap)}, "
                        f"{dollars(spent)} is spent and the next call could cost up to "
                        f"{dollars(highest)}"
                    )
            return _insert(connection, run_id, purpose, request, "started", highest)

    def finish(
        self, call_id: int, outcome: str, cost: Decimal, usage: TokenUsage | None, seconds: float
    ) -> None:
        usage = usage or TokenUsage(input_tokens=0, output_tokens=0)
        with self._transaction() as connection:
            connection.execute(
                """
                UPDATE calls SET outcome = ?, cost_nanodollars = ?, input_tokens = ?,
                    output_tokens = ?, cache_read_tokens = ?, cache_write_tokens = ?,
                    duration_ms = ?
                WHERE id = ?
                """,
                (
                    *(outcome, _nano(cost), usage.input_tokens, usage.output_tokens),
                    *(usage.cache_read_tokens, usage.cache_write_tokens),
                    *(round(seconds * 1000), call_id),
                ),
            )

    def record_cached(
        self, run_id: str, purpose: str, request: ModelRequest, reply: ModelReply, seconds: float
    ) -> None:
        """A reply from the disk cache. The tokens are those of the original call."""
        with self._transaction() as connection:
            call_id = _insert(connection, run_id, purpose, request, "started", Decimal(0), True)
        self.finish(call_id, reply.stop_reason, Decimal(0), reply.usage, seconds)

    def spent(self, run_id: str | None = None) -> Decimal:
        with self._transaction() as connection:
            return _spent(connection, run_id)

    def totals(self) -> list[Total]:
        """By day (UTC), purpose and model. The tokens leave out replies from the cache."""
        with self._transaction() as connection:
            rows = connection.execute(
                """
                SELECT substr(started_at, 1, 10), purpose, model, count(*), sum(from_cache),
                       sum(input_tokens * (1 - from_cache)), sum(output_tokens * (1 - from_cache)),
                       sum(cost_nanodollars)
                FROM calls GROUP BY 1, 2, 3 ORDER BY 1, 2, 3
                """
            ).fetchall()
        return [
            Total(day, purpose, model, calls, cached, read, written, Decimal(nano) / _NANO)
            for day, purpose, model, calls, cached, read, written, nano in rows
        ]


def _insert(
    connection: sqlite3.Connection,
    run_id: str,
    purpose: str,
    request: ModelRequest,
    outcome: str,
    cost: Decimal,
    from_cache: bool = False,
) -> int:
    thinking = (
        f"{request.thinking}, {request.effort} effort" if request.effort else request.thinking
    )
    row = connection.execute(
        """
        INSERT INTO calls (started_at, run_id, purpose, model, thinking, outcome,
                           cost_nanodollars, from_cache)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
        """,
        (
            *(datetime.now(UTC).isoformat(timespec="milliseconds"), run_id, purpose),
            *(request.model, thinking, outcome, _nano(cost), from_cache),
        ),
    ).fetchone()
    return int(row[0])


def _spent(connection: sqlite3.Connection, run_id: str | None = None) -> Decimal:
    row = connection.execute(
        "SELECT coalesce(sum(cost_nanodollars), 0) FROM calls WHERE ? IS NULL OR run_id = ?",
        (run_id, run_id),
    ).fetchone()
    return Decimal(row[0]) / _NANO


def _nano(cost: Decimal) -> int:
    return round(cost * _NANO)


def dollars(amount: Decimal) -> str:
    return f"${amount:.6f}" if amount % Decimal("0.01") else f"${amount:.2f}"


def main() -> int:
    settings = AssistantSettings()
    log = CallLog(settings.call_log_file)
    line = "{:<11} {:<14} {:<18} {:>6} {:>11} {:>10} {:>9} {:>12}"
    print(line.format("day (UTC)", "purpose", "model", "calls", "from cache", *_LAST_COLUMNS))
    for total in log.totals():
        print(
            line.format(
                *(total.day, total.purpose, total.model, total.calls, total.from_cache),
                *(total.input_tokens, total.output_tokens, f"${total.cost:.6f}"),
            )
        )
    print(f"\ntotal {dollars(log.spent())} of {dollars(settings.total_budget_usd)}")
    return 0


_LAST_COLUMNS = ("input", "output", "cost")

if __name__ == "__main__":
    sys.exit(main())
