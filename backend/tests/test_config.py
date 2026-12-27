"""Tests for copilot.config."""

import pytest
from pydantic import ValidationError

from copilot.config import MigrationSettings, Settings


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


def test_passwords_stay_hidden_when_settings_are_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COPILOT_DB_ADMIN_PASSWORD", "unit-test-admin")

    settings = MigrationSettings()

    assert settings.db_app_password.get_secret_value() == "unit-test-app"
    assert settings.db_admin_password.get_secret_value() == "unit-test-admin"
    for printed in (str(settings), repr(settings), str(settings.model_dump())):
        assert "unit-test" not in printed
    assert "unit-test" not in settings.model_dump_json()


def test_missing_password_is_rejected_without_printing_the_others() -> None:
    with pytest.raises(ValidationError) as exc_info:
        MigrationSettings()

    assert "db_admin_password" in str(exc_info.value)
    assert "unit-test-app" not in str(exc_info.value)
