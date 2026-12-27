"""Application settings, read from environment variables and the repo root .env file."""

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/src/copilot/config.py is three directories below the repo root.
_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    """Typed settings.

    Each field is read from a variable with the COPILOT_ prefix, for example
    COPILOT_LOG_LEVEL. Environment variables take priority over the .env file.
    An invalid value raises pydantic.ValidationError, which names the field and
    lists the allowed values.
    """

    model_config = SettingsConfigDict(
        env_prefix="COPILOT_",
        env_file=_ENV_FILE,
        extra="ignore",
    )

    environment: Literal["local", "test", "production"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
