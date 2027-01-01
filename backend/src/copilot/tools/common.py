"""What the three tools have in common."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict


class ToolInput(BaseModel):
    """An input that is not listed is refused, for example a role."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ToolOutput(BaseModel):
    """Our own words are only in notice and note. Everything else is data."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ToolFailedError(Exception):
    """A tool could not do its work. The text is for the model: short, and without any detail."""


@dataclass(frozen=True, slots=True)
class SessionTool[Input: ToolInput]:
    """A tool as one session has it. run knows the role already, so it takes only the input."""

    name: str
    title: str
    description: str
    input: type[Input]
    output: type[ToolOutput]
    run: Callable[[Input], Awaitable[ToolOutput]]


def schema_of(model: type[BaseModel], mode: Any = "validation") -> dict[str, Any]:
    """The JSON schema without the titles that Pydantic adds, which say nothing new."""

    def clean(value: Any, names: bool = False) -> Any:
        if isinstance(value, dict):
            return {
                key: clean(item, names=key in ("properties", "$defs"))
                for key, item in value.items()
                if names or key != "title"
            }
        return [clean(item) for item in value] if isinstance(value, list) else value

    schema: dict[str, Any] = clean(model.model_json_schema(mode=mode))
    schema.pop("description", None)  # The docstring is for programmers.
    return schema
