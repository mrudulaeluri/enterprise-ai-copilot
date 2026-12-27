"""Tests for copilot.config."""

import pytest
from pydantic import ValidationError

from copilot.config import Settings


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own environment and .env file out of the tests."""
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.delenv("COPILOT_ENVIRONMENT", raising=False)
    monkeypatch.delenv("COPILOT_LOG_LEVEL", raising=False)


def test_defaults() -> None:
    settings = Settings()

    assert settings.environment == "local"
    assert settings.log_level == "INFO"


def test_environment_variables_override_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COPILOT_ENVIRONMENT", "production")
    monkeypatch.setenv("COPILOT_LOG_LEVEL", "DEBUG")

    settings = Settings()

    assert settings.environment == "production"
    assert settings.log_level == "DEBUG"


@pytest.mark.parametrize(
    ("variable", "field", "allowed_value"),
    [
        ("COPILOT_ENVIRONMENT", "environment", "production"),
        ("COPILOT_LOG_LEVEL", "log_level", "WARNING"),
    ],
)
def test_invalid_value_is_rejected_with_a_clear_error(
    monkeypatch: pytest.MonkeyPatch, variable: str, field: str, allowed_value: str
) -> None:
    monkeypatch.setenv(variable, "nonsense")

    with pytest.raises(ValidationError) as exc_info:
        Settings()

    errors = exc_info.value.errors()
    assert [error["loc"] for error in errors] == [(field,)]
    assert allowed_value in errors[0]["msg"]
