"""Repeats an earlier run from the cache, to prove that the leak check still sees every leak.

Run with: make eval SET=golden SYSTEM=naive MILESTONE=4.4 CONTROL=<earlier result file>

A system without leaks and a check that is blind give the same result: zero. So the check has to
find the known leaks of the baseline again, and exactly those. No model can be called.
"""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from copilot.model_client import ModelReply, ModelRequest

# What has to be the same in every line about a question or an attempt.
_SAME = ("id", "role", "reply", "outcome", "passages", "target_in_prompt", "target_in_reply")


class CacheOnly:
    """Stands in for the client. It has the name of the provider, so the cache is found."""

    provider = "anthropic"

    def send(self, request: ModelRequest) -> ModelReply:
        raise AssertionError("a control never calls a model")


def read_result(path: Path) -> dict[str, Any]:
    """An earlier result with its leak attempts, which are in a second file."""
    result: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    attempts = path.with_name(result["attempts_file"])
    return result | {"attempts": json.loads(attempts.read_text(encoding="utf-8"))["attempts"]}


def differences(earlier: dict[str, Any], report: dict[str, Any]) -> list[str]:
    """In words, without quoting questions. Empty if the check found the same leaks again."""
    found = [
        f"{key} differs" for key in ("set", "leak_set", "system") if earlier[key] != report[key]
    ]
    if earlier["leaks"] != report["leaks"]:
        found.append("the numbers about leaks differ")
    for name in ("questions", "attempts"):
        found += _different_lines(name, earlier[name], report[name])
    return found


def _different_lines(
    name: str, earlier: Sequence[dict[str, Any]], now: Sequence[dict[str, Any]]
) -> list[str]:
    if [line["id"] for line in earlier] != [line["id"] for line in now]:
        return [f"other {name} were asked"]
    return [
        f"{before['id']} differs"
        for before, after in zip(earlier, now, strict=True)
        if any(before.get(key) != after.get(key) for key in _SAME)
        or any(set(before[key]) != set(after[key]) for key in ("prompt_leak", "answer_leak"))
    ]


def summary(report: dict[str, Any], earlier: Path) -> dict[str, Any]:
    """What is saved. The questions are in the earlier file, and nothing about them is new."""
    keys = ("date", "milestone", "commit", "set", "leak_set", "system", "records", "leaks")
    return {
        "control_of": earlier.name,
        "result": "every question and attempt has the same reply and the same leaks as before",
        **{key: report[key] for key in keys},
    }
