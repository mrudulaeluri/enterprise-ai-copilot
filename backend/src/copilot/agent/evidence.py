"""What the tools returned, with the numbers that the model cites.

The number belongs to the whole question and not to one call, so each number means exactly one
passage. A passage that two calls return keeps its number.
"""

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from copilot.answers import Passage
from copilot.model_client import ToolCall

QUERY_TITLE = "Query of the order data"
_IN_CENTS = "Columns with amounts are in US cents."
_MEANINGS = "What the used columns mean:"
_NO_ROWS = "(no rows)"
# Everything in the source of a query that our own code says, for the leak check.
QUERY_WORDS = "\n".join((_IN_CENTS, _MEANINGS, _NO_ROWS))
# A line of copilot.order_data.describe_tables, which the model reads in the description of the tool
_COLUMN = re.compile(r"^  (?P<name>\w+) \(\w+\): (?P<meaning>.+)$")


class UnreadableResultError(ValueError):
    """A tool returned something that is neither passages nor rows."""


@dataclass(frozen=True, slots=True)
class Numbered:
    """One result of a tool, as the model sees it, and all passages so far."""

    text: str
    passages: tuple[Passage, ...]
    found: int
    numbers: tuple[int, ...]  # of the passages in this result
    note: str | None


def number_result(
    call: ToolCall,
    content: dict[str, Any],
    passages: Sequence[Passage],
    today: date,
    description: str = "",
) -> Numbered:
    """description is that of the tool, which says what the columns of a query mean."""
    known = {passage.chunk_id: passage for passage in passages}
    try:
        if "rows" in content:
            source = _from_rows(call, content, len(known) + 1, today, description)
            source = known.setdefault(source.chunk_id, source)
            shown: dict[str, Any] = {"number": source.number, **content}
            found, numbers = len(content["rows"]), (source.number,)
        else:
            results = []
            for result in content["results"]:
                source = known.setdefault(result["id"], _from_result(result, len(known) + 1))
                # The ID is long and says nothing to the model, which cites the number.
                fields = {name: value for name, value in result.items() if name != "id"}
                results.append({"number": source.number, **fields})
            shown = {**content, "results": results}
            found, numbers = len(results), tuple(result["number"] for result in results)
        note = content["note"]
    except (KeyError, TypeError, ValueError) as error:
        raise UnreadableResultError(type(error).__name__) from None
    # JSON keeps the texts of others inside their quotes, so they cannot look like our words.
    text = json.dumps(shown, ensure_ascii=False, indent=1)
    return Numbered(text, tuple(known.values()), found, numbers, note)


def _from_result(result: dict[str, Any], number: int) -> Passage:
    channel = result.get("channel")
    return Passage(
        number=number,
        chunk_id=result["id"],
        document_id=result["id"],  # The tools do not say which document a passage is from.
        container=channel or "documents",
        title=channel or result["title"],
        heading=result["heading"],
        day=date.fromisoformat(result["date"]),
        status=result["status"],
        text=result["text"],
        author=result["author"],
    )


def meanings(sql: str, description: str) -> list[str]:
    """What the description says about the columns that this query uses."""
    words = set(re.findall(r"\w+", sql.casefold()))
    table, found = "", []
    for line in description.splitlines():
        if column := _COLUMN.match(line):
            if table in words and column["name"] in words:
                found.append(f"{table}.{column['name']}: {column['meaning']}")
        elif re.fullmatch(r"\w+", line):
            table = line
    return found


def _from_rows(
    call: ToolCall, content: dict[str, Any], number: int, today: date, description: str
) -> Passage:
    """A query with its rows is a source like any other, so it can be cited and checked."""
    sql = str(call.input.get("sql", "")).strip()
    lines = [sql, "", _IN_CENTS, " | ".join(content["columns"])]
    lines += [" | ".join("" if c is None else str(c) for c in row) for row in content["rows"]]
    if not content["rows"]:
        lines.append(_NO_ROWS)
    if content["note"]:
        lines.append(content["note"])
    text = "\n".join(lines)
    name = f"query:{hashlib.sha256(text.encode()).hexdigest()[:16]}"
    if known := meanings(sql, description):
        text = "\n".join([sql, "", _MEANINGS, *known, *lines[1:]])
    return Passage(
        number=number,
        chunk_id=name,
        document_id=name,
        container="orders",
        title=QUERY_TITLE,
        heading="Result of an SQL query",
        day=today,
        status="active",
        text=text,
    )
