"""The normal sync, which also writes down its comparisons and its requests to Slack.

Run by evaluation.sync_timing: python -m evaluation.timed_sync <folder> [--blind]

It is the same program as make sync. --blind takes away the events of Slack and the changes of
Drive, so that only the complete comparisons can find anything. The files in the folder contain
times, methods and status codes, never an address, an ID or a text.
"""

import argparse
import json
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2

import copilot.sync
from copilot.drive.api import Change, Drive
from copilot.drive.source import http_client
from copilot.drive.sync import DriveSync
from copilot.slack.socket import Received
from copilot.slack.sync import SlackSync


class Notebook:
    """Appends lines to files. Both syncs write at the same time."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._lock = threading.Lock()

    def write(self, name: str, **values: object) -> None:
        with self._lock, (self._folder / f"{name}.jsonl").open("a") as file:
            file.write(json.dumps(values) + "\n")


def count_requests(notebook: Notebook, client: Callable[..., httpx2.Client]) -> Callable[..., Any]:
    def note(response: httpx2.Response) -> None:
        if response.request.url.host == "slack.com":
            method = response.request.url.path.rpartition("/")[2]
            notebook.write("requests", at=time.time(), method=method, status=response.status_code)

    def create(*arguments: Any, **options: Any) -> httpx2.Client:
        http = client(*arguments, **options)
        http.event_hooks = {"response": [note]}
        return http

    return create


def time_comparisons(notebook: Notebook) -> None:
    slack_compare, drive_check = SlackSync.compare, DriveSync.check

    def timed(source: str, work: Callable[[], None]) -> None:
        started = time.time()
        notebook.write("comparisons", source=source, started=started)
        work()
        notebook.write("comparisons", source=source, started=started, seconds=time.time() - started)

    def compare(sync: SlackSync) -> None:
        timed("slack", lambda: slack_compare(sync))

    def check(sync: DriveSync, *, compare: bool = False) -> None:
        if compare:
            timed("drive", lambda: drive_check(sync, compare=True))
        else:
            drive_check(sync)

    SlackSync.compare = compare  # type: ignore[assignment, method-assign]
    DriveSync.check = check  # type: ignore[assignment, method-assign]


def lose_events() -> None:
    """Drive says that nothing has changed, and Slack only that a connection was made."""
    changes, note = Drive.changes, SlackSync.note

    def no_changes(drive: Drive, position: str) -> tuple[list[Change], str]:
        return [], changes(drive, position)[1]

    def only_connections(sync: SlackSync, received: Received) -> None:
        if received.event is None:
            note(sync, received)

    Drive.changes = no_changes  # type: ignore[assignment, method-assign]
    SlackSync.note = only_connections  # type: ignore[assignment, method-assign]


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.timed_sync")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--blind", action="store_true")
    arguments = parser.parse_args()
    notebook = Notebook(arguments.folder)
    copilot.sync.http_client = count_requests(notebook, http_client)  # type: ignore[attr-defined]
    time_comparisons(notebook)
    if arguments.blind:
        lose_events()
    return copilot.sync.main()


if __name__ == "__main__":
    sys.exit(main())
