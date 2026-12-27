"""Shared fixtures."""

import os

import pytest

from copilot.config import MigrationSettings, Settings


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
