"""P0-3 guard tests: a fake key never appears in captured log output."""

from __future__ import annotations

import io
import json
import logging
import secrets
import string
from collections.abc import Iterator

import pytest
from pydantic import SecretStr

from tradeplat.logging import (
    REDACTED,
    clear_registered_secrets,
    configure_logging,
    get_logger,
    register_secret,
    register_secrets,
)


def _rand(n: int, alphabet: str = string.ascii_letters + string.digits) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(n))


@pytest.fixture
def stream() -> Iterator[io.StringIO]:
    buf = io.StringIO()
    configure_logging("DEBUG", stream=buf)
    yield buf
    clear_registered_secrets()
    logging.getLogger().handlers.clear()


def _lines(buf: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]


def test_output_is_json_lines(stream: io.StringIO) -> None:
    get_logger("t").info("hello", n=1)
    (line,) = _lines(stream)
    assert line["event"] == "hello"
    assert line["n"] == 1
    assert line["level"] == "info"
    assert "timestamp" in line


def test_secretstr_field_is_redacted(stream: io.StringIO) -> None:
    fake = _rand(40)
    get_logger("t").info("creds", creds=SecretStr(fake), nested={"inner": SecretStr(fake)})
    out = stream.getvalue()
    assert fake not in out
    assert REDACTED in out


def test_sensitive_key_names_are_redacted(stream: io.StringIO) -> None:
    fake = _rand(24)
    get_logger("t").info("x", api_key=fake, headers={"Authorization": fake}, password=fake)
    assert fake not in stream.getvalue()


@pytest.mark.parametrize(
    "make_fake",
    [
        lambda: "AKIA" + _rand(16, string.ascii_uppercase + "234567"),
        lambda: "ghp_" + _rand(36),
        lambda: "sk-ant-" + _rand(40),
    ],
    ids=["aws", "github", "sk-style"],
)
def test_key_patterns_in_free_text_are_redacted(stream: io.StringIO, make_fake: object) -> None:
    assert callable(make_fake)
    fake = make_fake()
    get_logger("t").info(f"loaded key {fake} for request")
    assert fake not in stream.getvalue()


def test_credentials_in_urls_and_assignments_are_redacted(stream: io.StringIO) -> None:
    pw, sec = _rand(20), _rand(32)
    log = get_logger("t")
    log.info(f"connecting to postgresql://app:{pw}@db:5432/trading")
    log.info(f"config ALPACA_API_SECRET_KEY={sec}")
    log.info(f"header Authorization: Bearer {sec}")
    out = stream.getvalue()
    assert pw not in out
    assert sec not in out


def test_registered_secret_is_redacted_anywhere(stream: io.StringIO) -> None:
    # No recognizable shape: only exact-value registration can catch it.
    fake = _rand(30)
    register_secret(SecretStr(fake))
    get_logger("t").info("odd", note=f"value was {fake}!", items=[fake])
    assert fake not in stream.getvalue()


def test_secret_in_exception_and_traceback_is_redacted(stream: io.StringIO) -> None:
    fake = _rand(30)
    register_secret(fake)
    shaped = "ghp_" + _rand(36)
    try:
        raise RuntimeError(f"broker rejected key {fake} / {shaped}")
    except RuntimeError:
        get_logger("t").exception("boom")
    out = stream.getvalue()
    assert "Traceback" in out
    assert fake not in out
    assert shaped not in out


def test_stdlib_logger_records_are_redacted_too(stream: io.StringIO) -> None:
    fake = _rand(30)
    register_secret(fake)
    std = logging.getLogger("thirdparty")
    std.warning("third party says %s", fake)
    try:
        raise ValueError(fake)
    except ValueError:
        std.exception("failed")
    out = stream.getvalue()
    assert "Traceback" in out
    assert fake not in out
    assert all(isinstance(line, dict) for line in _lines(stream))


def test_settings_secrets_registered_from_config(
    stream: io.StringIO, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tradeplat.config import get_settings

    fake = _rand(32)
    monkeypatch.setenv("TRADING_MODE", "paper")
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", fake)
    get_settings.cache_clear()
    try:
        register_secrets(get_settings().secret_values())
        get_logger("t").info(f"plain mention {fake}")
    finally:
        get_settings.cache_clear()
    assert fake not in stream.getvalue()


def test_uvicorn_loggers_are_routed_through_redaction() -> None:
    # Simulate uvicorn having installed its own handler before we configure.
    uv_logger = logging.getLogger("uvicorn.error")
    rogue = io.StringIO()
    uv_logger.addHandler(logging.StreamHandler(rogue))
    uv_logger.propagate = False

    buf = io.StringIO()
    configure_logging("INFO", stream=buf)
    fake = _rand(30)
    register_secret(fake)
    try:
        uv_logger.info("server says %s", fake)
        assert rogue.getvalue() == ""
        assert "server says" in buf.getvalue()
        assert fake not in buf.getvalue()
    finally:
        clear_registered_secrets()
        logging.getLogger().handlers.clear()
