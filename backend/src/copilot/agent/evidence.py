"""What the tools returned, with the numbers that the model cites.

The number belongs to the whole question and not to one call, so each number means exactly one
passage. A passage that two calls return keeps its number.
"""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from copilot.answers import Passage
from copilot.model_client import ToolCall

QUERY_TITLE = "Query of the order data"
_IN_CENTS = "Columns with amounts are in US cents."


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
    call: ToolCall, content: dict[str, Any], passages: Sequence[Passage], today: date
) -> Numbered:
    known = {passage.chunk_id: passage for passage in passages}
    try:
        if "rows" in content:
            source = _from_rows(call, content, len(known) + 1, today)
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
    )


def _from_rows(call: ToolCall, content: dict[str, Any], number: int, today: date) -> Passage:
    """A query with its rows is a source like any other, so it can be cited and checked."""
    lines = [str(call.input.get("sql", "")).strip(), "", _IN_CENTS, " | ".join(content["columns"])]
    lines += [" | ".join("" if c is None else str(c) for c in row) for row in content["rows"]]
    if not content["rows"]:
        lines.append("(no rows)")
    if content["note"]:
        lines.append(content["note"])
    text = "\n".join(lines)
    name = f"query:{hashlib.sha256(text.encode()).hexdigest()[:16]}"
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
