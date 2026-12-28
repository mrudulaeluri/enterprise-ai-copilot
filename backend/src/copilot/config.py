"""Application settings, read from environment variables and the repo root .env file."""

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# In a source checkout, backend/src/copilot/config.py is three directories below
# the repo root. In the container the package is installed in site-packages, so
# this path does not exist, and settings come from environment variables alone.
_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"

# The database user the API connects as. Its limits are set in copilot.bootstrap.
APP_ROLE = "copilot_app"


class Settings(BaseSettings):
    """Typed settings for the API.

    Each field is read from a variable with the COPILOT_ prefix, for example
    COPILOT_LOG_LEVEL. Environment variables take priority over the .env file.
    An invalid value raises pydantic.ValidationError, which names the field and
    lists the allowed values.
    """

    model_config = SettingsConfigDict(
        env_prefix="COPILOT_",
        env_file=_ENV_FILE,
        extra="ignore",
        # Without this, a "missing field" error prints every other input value,
        # including passwords.
        hide_input_in_errors=True,
    )

    environment: Literal["local", "test", "production"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    db_host: str = "127.0.0.1"
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: str = "copilot"
    db_app_password: SecretStr = Field(min_length=1)


class MigrationSettings(Settings):
    """Settings for the one-time jobs, which get the admin user. The API never does."""

    db_admin_user: str = "copilot_admin"
    db_admin_password: SecretStr = Field(min_length=1)
