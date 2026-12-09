"""P0-2 guard tests: the trading mode lock and secret-safe settings."""

from __future__ import annotations

import secrets

import pytest
from pydantic import ValidationError

from tradeplat.config import Settings, get_settings

SECRET_FIELDS = (
    "DATABASE_URL",
    "MIGRATIONS_DATABASE_URL",
    "ALPACA_API_KEY_ID",
    "ALPACA_API_SECRET_KEY",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("TRADING_MODE", "LOG_LEVEL", *SECRET_FIELDS):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()


def test_paper_mode_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRADING_MODE", "paper")
    assert get_settings().TRADING_MODE == "paper"


@pytest.mark.parametrize("mode", ["live", "LIVE", "Paper", "", "production"])
def test_non_paper_mode_fails_at_startup(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setenv("TRADING_MODE", mode)
    with pytest.raises(ValidationError):
        get_settings()


def test_missing_mode_fails_closed() -> None:
    with pytest.raises(ValidationError):
        get_settings()


def test_mode_cannot_be_changed_after_load(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRADING_MODE", "paper")
    settings = get_settings()
    with pytest.raises(ValidationError):
        settings.TRADING_MODE = "live"  # type: ignore[assignment]


def test_settings_repr_and_str_show_no_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRADING_MODE", "paper")
    planted = {name: f"fake-{name.lower()}-{secrets.token_hex(16)}" for name in SECRET_FIELDS}
    for name, value in planted.items():
        monkeypatch.setenv(name, value)

    settings = get_settings()
    rendered = [repr(settings), str(settings), settings.model_dump_json()]

    for value in planted.values():
        for text in rendered:
            assert value not in text
    # The values are still usable by code that explicitly asks for them.
    assert settings.ALPACA_API_SECRET_KEY is not None
    assert settings.ALPACA_API_SECRET_KEY.get_secret_value() == planted["ALPACA_API_SECRET_KEY"]


def test_validation_error_does_not_echo_input(monkeypatch: pytest.MonkeyPatch) -> None:
    marker = f"live-{secrets.token_hex(8)}"
    monkeypatch.setenv("TRADING_MODE", marker)
    with pytest.raises(ValidationError) as excinfo:
        get_settings()
    assert marker not in str(excinfo.value)


def test_dotenv_file_is_not_read(tmp_path: object, monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path

    assert isinstance(tmp_path, Path)
    (tmp_path / ".env").write_text("TRADING_MODE=paper\n")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValidationError):
        Settings()  # type: ignore[call-arg]
