"""Shared fixtures."""

import os
from pathlib import Path

import httpx2
import pytest

from copilot.config import (
    AssistantSettings,
    DriveSettings,
    MigrationSettings,
    OrderSettings,
    Settings,
    SlackSettings,
)
from evaluation.questions import QuestionSets, load_question_sets
from larkfield.load import Larkfield, load_larkfield


@pytest.fixture(autouse=True)
def isolated_settings(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own environment and .env file out of the unit tests."""
    if request.node.get_closest_marker("integration"):
        return
    # Pydantic gives each subclass its own copy of the configuration.
    for settings_class in (
        Settings,
        MigrationSettings,
        OrderSettings,
        AssistantSettings,
        DriveSettings,
        SlackSettings,
    ):
        monkeypatch.setitem(settings_class.model_config, "env_file", None)
    for name in os.environ:
        if name.startswith("COPILOT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("COPILOT_DB_APP_PASSWORD", "unit-test-app")


@pytest.fixture(autouse=True)
def no_model_calls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No test may reach a model, or touch the developer's record of real calls."""

    def refuse(self: httpx2.HTTPTransport, request: httpx2.Request) -> httpx2.Response:
        raise AssertionError(f"a test tried to reach {request.url.host}")

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", refuse)
    monkeypatch.setenv("COPILOT_MODEL_CALLS_FOLDER", str(tmp_path / "model-calls"))


@pytest.fixture(autouse=True)
def no_real_drive(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No test may find the credentials for Google Drive, also not an integration test."""
    monkeypatch.setenv("COPILOT_DRIVE_FOLDER", str(tmp_path / "drive"))


@pytest.fixture(autouse=True)
def no_real_slack(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No test may find the tokens for Slack, or open a WebSocket."""

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("a test tried to open a WebSocket")

    monkeypatch.setenv("COPILOT_SLACK_FOLDER", str(tmp_path / "slack"))
    monkeypatch.setattr("copilot.slack.socket.connect_websocket", refuse)


@pytest.fixture(scope="session")
def larkfield() -> Larkfield:
    """All facts, orders, documents and messages, built once for all tests."""
    return load_larkfield()


@pytest.fixture(scope="session")
def sets(larkfield: Larkfield) -> QuestionSets:
    """All questions and leak attempts."""
    return load_question_sets(larkfield=larkfield)
