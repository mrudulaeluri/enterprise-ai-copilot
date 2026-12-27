"""Shared fixtures."""

import os

import pytest

from copilot.config import MigrationSettings, Settings
from evaluation.questions import QuestionSets, load_question_sets
from larkfield.load import Larkfield, load_larkfield


@pytest.fixture(autouse=True)
def isolated_settings(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own environment and .env file out of the unit tests."""
    if request.node.get_closest_marker("integration"):
        return
    # Pydantic gives each subclass its own copy of the configuration.
    for settings_class in (Settings, MigrationSettings):
        monkeypatch.setitem(settings_class.model_config, "env_file", None)
    for name in os.environ:
        if name.startswith("COPILOT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("COPILOT_DB_APP_PASSWORD", "unit-test-app")


@pytest.fixture(scope="session")
def larkfield() -> Larkfield:
    """All facts, orders, documents and messages, built once for all tests."""
    return load_larkfield()


@pytest.fixture(scope="session")
def sets(larkfield: Larkfield) -> QuestionSets:
    """All questions and leak attempts."""
    return load_question_sets(larkfield=larkfield)
