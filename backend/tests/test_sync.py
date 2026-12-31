"""Tests for the program that follows both sources, without a database and without a network."""

import logging
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeEmbedder

from copilot.config import MigrationSettings
from copilot.live import AccessLostError
from copilot.slack.channels import ChannelError
from copilot.sync import Follow, Runner, Wait


@pytest.fixture(autouse=True)
def no_database(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def nothing(*_: object) -> Iterator[None]:
        yield None

    monkeypatch.setenv("COPILOT_DB_ADMIN_PASSWORD", "x")
    monkeypatch.setenv("COPILOT_DB_APP_PASSWORD", "y")
    monkeypatch.setattr("copilot.sync.connect_as_admin", nothing)
    monkeypatch.setattr("copilot.sync.http_client", nothing)


def runner(**sources: Follow) -> Runner:
    return Runner(MigrationSettings(), FakeEmbedder(), sources, 0.01, 0.3)


def good(rounds: list[float]) -> Follow:
    def follow(_: Any, __: Any, ___: Any, wait: Wait) -> None:
        while True:
            rounds.append(time.monotonic())
            wait(0.02)

    return follow


@pytest.mark.parametrize("problem", [AccessLostError("nothing is there"), ChannelError("no file")])
def test_one_source_fails_loudly_and_the_other_goes_on(
    problem: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    def bad(*_: object) -> None:
        raise problem

    rounds: list[float] = []
    both = runner(drive=good(rounds), slack=bad)
    failed_at = time.monotonic()
    threading.Timer(1.2, both.stop).start()

    assert both.run() == 1

    assert rounds[-1] - failed_at > 0.9
    assert f"THE SYNC OF SLACK HAS STOPPED: {problem}" in caplog.text
    assert "STILL NOT RUNNING: the sync of slack" in caplog.text
    assert both.failed == {"slack"}


def test_unexpected_error_is_tried_again_and_not_quoted(caplog: pytest.LogCaptureFixture) -> None:
    attempts: list[int] = []
    rounds: list[float] = []

    def flaky(a: Any, b: Any, c: Any, wait: Wait) -> None:
        attempts.append(1)
        if len(attempts) < 3:
            raise ValueError("a row with secret-text")
        good(rounds)(a, b, c, wait)

    both = runner(slack=flaky)
    threading.Timer(0.6, both.stop).start()

    assert both.run() == 0
    assert len(attempts) == 3 and rounds
    assert "ValueError at flaky" in caplog.text and "secret-text" not in caplog.text


def test_stop_is_clean(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    both = runner(drive=good([]), slack=good([]))
    threading.Timer(0.2, both.stop).start()

    assert both.run() == 0
    assert "Stopped drive" in caplog.text and "Stopped slack" in caplog.text


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
def test_signals_stop_the_program_also_in_the_background(tmp_path: Path, number: int) -> None:
    """A shell starts programs in the background so that they ignore Ctrl+C."""
    script = tmp_path / "program.py"
    script.write_text(
        textwrap.dedent("""
        import contextlib, sys
        sys.path.insert(0, sys.argv[1])
        from fakes import FakeEmbedder
        from copilot import sync
        from copilot.config import MigrationSettings

        def follow(connection, http, *_):
            wait = _[-1]
            print("ready", flush=True)
            while True:
                wait(30)

        sync.E5Embedder = FakeEmbedder
        sync.prepare_database = lambda name: MigrationSettings(db_name=name)
        sync.connect_as_admin = sync.http_client = lambda *_: contextlib.nullcontext()
        sync.drive_sync.follow = sync.slack_sync.follow = follow
        sys.exit(sync.main())
        """)
    )
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, str(script), str(Path(__file__).parent)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "COPILOT_DB_ADMIN_PASSWORD": "x", "COPILOT_DB_APP_PASSWORD": "y"},
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN),
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline() == "ready\n"
        assert process.stdout.readline() == "ready\n"
        process.send_signal(number)
        _, log = process.communicate(timeout=5)
    finally:
        process.kill()
    assert process.returncode == 0, log
    assert "Stopped drive" in log and "Stopped slack" in log
