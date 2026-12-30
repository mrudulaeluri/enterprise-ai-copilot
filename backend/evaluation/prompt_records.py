"""Keeps every request to a model, exactly as it is sent, for the leak check.

copilot.metered_model calls the recorder at the last point before a request goes to the client,
or is answered from the cache. The recorder writes it to a file before the call is made. Which
question it belongs to comes from the runner, not from the system that is measured. A call that
the runner knows nothing about is recorded too, and later fails the run.

The files contain full prompts, so they stay in the folder that Git ignores.
"""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from copilot.model_client import ModelRequest

# The judge may see the expected answer, so its calls are kept apart and not checked for leaks.
type Kind = Literal["answer", "judge"]


class PromptRecord(BaseModel):
    """One request. A question has several if the system calls the model several times."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Kind
    item_id: str | None
    role: str | None
    system: str | None
    purpose: str
    from_cache: bool
    # How many passages the searches for this question had returned. None without any search.
    passages_found: int | None
    request: ModelRequest


@dataclass(slots=True)
class _Asking:
    kind: Kind
    item_id: str
    role: str
    system: str
    passages_found: int | None = None


_asking: ContextVar[_Asking | None] = ContextVar("asking", default=None)


@contextmanager
def asking(item_id: str, role: str, system: str, kind: Kind = "answer") -> Iterator[None]:
    """Everything that this thread sends in the meantime belongs to this question."""
    token = _asking.set(_Asking(kind, item_id, role, system))
    try:
        yield
    finally:
        _asking.reset(token)


def note_search(passages: int) -> None:
    """Every system reports what its searches return, so that a lost passage is noticed."""
    current = _asking.get()
    if current is not None:
        current.passages_found = (current.passages_found or 0) + passages


class PromptRecorder:
    """Writes the records of one run to a new folder, one line for each request."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=False)
        self._folder = folder
        self._lock = threading.Lock()

    def _file(self, kind: Kind) -> Path:
        return self._folder / f"{kind}.jsonl"

    def record(self, request: ModelRequest, purpose: str, from_cache: bool) -> None:
        current = _asking.get()
        record = PromptRecord(
            kind=current.kind if current else "answer",
            item_id=current.item_id if current else None,
            role=current.role if current else None,
            system=current.system if current else None,
            purpose=purpose,
            from_cache=from_cache,
            passages_found=current.passages_found if current else None,
            request=request,
        )
        line = record.model_dump_json() + "\n"
        with self._lock, self._file(record.kind).open("a", encoding="utf-8") as file:
            file.write(line)

    def read(self, kind: Kind) -> list[PromptRecord]:
        """The records as they are in the file."""
        file = self._file(kind)
        if not file.exists():
            return []
        with file.open(encoding="utf-8") as lines:
            return [PromptRecord.model_validate_json(line) for line in lines]
