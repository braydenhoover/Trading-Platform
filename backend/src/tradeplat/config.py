"""Application settings, loaded from the process environment only.

Guardrails (P0-2):
- ``TRADING_MODE`` accepts only ``"paper"``. Anything else, or a missing value,
  fails at startup. There is no live-trading code path in Milestone 1.
- Credentials are ``SecretStr`` so ``repr()``/``str()``/logs show ``**********``.
- No ``.env`` file is read by the app. Values come from the environment (or a
  secret store that populates it). ``.env.example`` lists variable names only.
- Validation errors never echo input values, so a bad secret cannot leak via
  an error message.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,
        case_sensitive=True,
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,
    )

    # Required, no default: an unset mode fails closed.
    TRADING_MODE: Literal["paper"]

    # Postgres DSNs contain passwords, so they are secrets too.
    # Optional until P0-4/P0-5 wire up the database.
    DATABASE_URL: SecretStr | None = None
    MIGRATIONS_DATABASE_URL: SecretStr | None = None

    # Broker credentials. Not needed in Phase 0; the adapter (Phase 3) will
    # require them.
    ALPACA_API_KEY_ID: SecretStr | None = None
    ALPACA_API_SECRET_KEY: SecretStr | None = None

    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    def secret_values(self) -> list[SecretStr]:
        """All secret fields that are set, for registering with log redaction."""
        return [v for v in self.__dict__.values() if isinstance(v, SecretStr)]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load settings once. Call at startup so a bad config fails fast."""
    return Settings()  # type: ignore[call-arg]  # values come from the environment
