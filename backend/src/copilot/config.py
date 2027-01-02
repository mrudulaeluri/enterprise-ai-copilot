"""Application settings, read from environment variables and the repo root .env file."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# In a source checkout, backend/src/copilot/config.py is three directories below
# the repo root. In the container the package is installed in site-packages, so
# this path does not exist, and settings come from environment variables alone.
_ROOT = Path(__file__).resolve().parents[3]
_ENV_FILE = _ROOT / ".env"

_CONFIG = SettingsConfigDict(
    env_prefix="COPILOT_",
    env_file=_ENV_FILE,
    extra="ignore",
    # Without this, a "missing field" error prints every other input value,
    # including passwords.
    hide_input_in_errors=True,
)

# The database user the API connects as. Its limits are set in copilot.bootstrap.
APP_ROLE = "copilot_app"


class Settings(BaseSettings):
    """Typed settings for the API.

    Each field is read from a variable with the COPILOT_ prefix, for example
    COPILOT_LOG_LEVEL. Environment variables take priority over the .env file.
    An invalid value raises pydantic.ValidationError, which names the field and
    lists the allowed values.
    """

    model_config = _CONFIG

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


class OrderSettings(BaseSettings):
    """The passwords of the database users that query orders. The API does not get them."""

    model_config = _CONFIG

    db_orders_support_password: SecretStr | None = None
    db_orders_manager_password: SecretStr | None = None

    def password(self, role: str) -> SecretStr:
        """Raises MissingPasswordError, which names the variable."""
        value = getattr(self, f"db_orders_{role}_password", None)
        if not isinstance(value, SecretStr) or not value.get_secret_value():
            raise MissingPasswordError(
                f'COPILOT_DB_ORDERS_{role.upper()}_PASSWORD is not set, run "make setup" first'
            )
        return value


class MissingPasswordError(ValueError):
    """A role may read orders, but there is no password for its database user."""


class AssistantSettings(BaseSettings):
    """Settings for calling a language model. No container gets them yet."""

    model_config = _CONFIG

    # Missing is allowed, so that everything except a model call works without a key.
    anthropic_api_key: SecretStr | None = None
    model: str = "claude-haiku-5-5"
    # Not every model can turn thinking off. Claude Sonnet 5.6 cannot.
    thinking: Literal["disabled", "adaptive"] = "disabled"
    # Thinking counts toward this limit too. The SDK refuses more than about 21,000 here.
    max_output_tokens: int = Field(default=2048, ge=1, le=20_000)

    run_budget_usd: Decimal = Field(default=Decimal("0.25"), gt=0)
    total_budget_usd: Decimal = Field(default=Decimal(10), gt=0)
    # The record of all calls and the cached replies. Git ignores the folder.
    model_calls_folder: Path = _ROOT / ".model-calls"

    # Larkfield's data ends on this day, so this is "today" for the assistant.
    current_date: date = date(2026, 12, 15)
    # Names in this domain and below may stand in an answer. All other addresses are removed.
    company_domain: str = ".larkfield.example"

    # Checks each answer before it is shown, see docs/verifier.md.
    verifier: bool = True
    verifier_model: str = "claude-haiku-5-5"
    verifier_thinking: Literal["disabled", "adaptive"] = "adaptive"
    verifier_effort: Literal["low", "medium", "high"] | None = "low"  # only with thinking
    # Thinking counts here too. A reply that is cut off means an unchecked answer.
    verifier_output_tokens: int = Field(default=4000, gt=0)
    # After this time the answer is shown as not checked.
    verifier_seconds: float = Field(default=10, gt=0)

    @field_validator("anthropic_api_key")
    @classmethod
    def _check_key(cls, key: SecretStr | None) -> SecretStr | None:
        """An empty entry means no key. A key that cannot be sent is refused here, because
        the error of the HTTP library would quote it."""
        text = key.get_secret_value().strip() if key else ""
        if not text:
            return None
        if not all("!" <= character <= "~" for character in text):
            raise ValueError("the key contains spaces or unusual characters")
        return SecretStr(text)

    @property
    def call_log_file(self) -> Path:
        return self.model_calls_folder / "calls.sqlite3"

    @property
    def traces_folder(self) -> Path:
        """What the agent did for each question."""
        return self.model_calls_folder / "traces"

    @property
    def reply_cache_folder(self) -> Path:
        return self.model_calls_folder / "cache"


class DriveSettings(BaseSettings):
    """Settings for Google Drive. The credential files stay outside of the repository."""

    model_config = _CONFIG

    drive_folder: Path = Path("~/.config/larkfield")
    # The live copy has a database of its own, so it can never change a measurement.
    live_db_name: str = "copilot_live"

    def _file(self, name: str) -> Path:
        return self.drive_folder.expanduser() / name

    @property
    def uploader_file(self) -> Path:
        """The OAuth client of the desktop app, which signs a person in."""
        return self._file("drive-uploader.json")

    @property
    def uploader_token_file(self) -> Path:
        return self._file("drive-token.json")

    @property
    def reader_file(self) -> Path:
        """The key of the service account that the sync reads with."""
        return self._file("drive-reader.json")

    @property
    def folders_file(self) -> Path:
        """The IDs of the root and the top folders, each top folder with its label."""
        return self._file("drive-folders.json")


class SlackSettings(BaseSettings):
    """Settings for Slack. The tokens stay outside of the repository."""

    model_config = _CONFIG

    slack_folder: Path = Path("~/.config/larkfield")

    @property
    def tokens_file(self) -> Path:
        """The tokens of the seeder and of the reader."""
        return self.slack_folder.expanduser() / "slack.json"

    @property
    def channels_file(self) -> Path:
        """The IDs of the channels, each with its label."""
        return self.slack_folder.expanduser() / "slack-channels.json"
