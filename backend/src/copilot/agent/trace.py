"""What the agent did for one question: every round, every tool, with time, tokens and cost.

A trace has the inputs that the model wrote, and never a text that a tool returned. The normal log
has neither, only numbers. The full prompts are recorded elsewhere, see docs/evaluation.md.
"""

import os
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class Step(BaseModel):
    """One call of the model or of a tool."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["decide", "tool", "answer"]
    round: int
    started: float  # seconds after the question
    seconds: float
    outcome: str  # the stop reason of the model, or ok, refused, failed, timeout, not_run
    # Of a call of the model
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Decimal = Decimal(0)
    from_cache: bool = False
    # Of a tool
    tool: str | None = None
    input: dict[str, Any] | None = None
    found: int = 0  # passages or rows
    numbers: tuple[int, ...] = ()  # which ones, as the answer cites them
    message: str | None = None  # our own short words about an error or about something missing


class Trace(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    question: str
    outcome: str
    limit: str | None
    rounds: int
    calls: int
    passages: int
    seconds: float
    tokens: int
    cost_usd: Decimal
    steps: tuple[Step, ...]

    @property
    def model_calls(self) -> int:
        return sum(step.kind != "tool" for step in self.steps)

    def log_line(self) -> str:
        """Without the question and without any input."""
        tools = ", ".join(
            f"{s.tool} {s.outcome} {s.found} {s.seconds:.2f}s" for s in self.steps if s.tool
        )
        return (
            f"{self.outcome} after {self.rounds} rounds, {self.calls} calls, limit {self.limit}, "
            f"{self.passages} passages, {self.seconds:.2f}s, {self.tokens} tokens, "
            f"${self.cost_usd:.6f} ({tools or 'no tools'})"
        )

    def save(self, folder: Path, name: str | None = None) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        file = folder / f"{name or uuid.uuid4().hex}.json"
        unfinished = file.with_suffix(f".{uuid.uuid4().hex}.tmp")
        unfinished.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        os.replace(unfinished, file)
        return file
