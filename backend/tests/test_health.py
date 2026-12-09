"""P0-5: health endpoints, with the database down (unit) and up (integration)."""

from __future__ import annotations

import os
import socket
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from tradeplat.api.main import create_app
from tradeplat.config import get_settings
from tradeplat.db import make_engine


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
    return port  # nothing listens here once the socket closes


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TRADING_MODE", "paper")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


FAKE_PASSWORD = "fake-" + os.urandom(8).hex()


@pytest.fixture
def db_down_client() -> Iterator[TestClient]:
    url = f"postgresql+psycopg://app:{FAKE_PASSWORD}@127.0.0.1:{_closed_port()}/trading"
    with TestClient(create_app(lambda: make_engine(url))) as client:
        yield client


def test_healthz_is_ok_even_when_db_is_down(db_down_client: TestClient) -> None:
    resp = db_down_client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_readyz_is_503_when_db_is_down(db_down_client: TestClient) -> None:
    resp = db_down_client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json() == {"status": "unavailable", "checks": {"db": "down"}}
    # No connection details or credentials leak to the caller.
    assert FAKE_PASSWORD not in resp.text
    assert "127.0.0.1" not in resp.text


def test_app_refuses_to_start_in_live_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRADING_MODE", "live")
    get_settings.cache_clear()
    with (
        pytest.raises(ValidationError),
        TestClient(create_app(lambda: make_engine("postgresql+psycopg://x@127.0.0.1:1/x"))),
    ):
        pass


@pytest.mark.integration
def test_readyz_is_200_when_db_is_up() -> None:
    with TestClient(create_app()) as client:
        resp = client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ready", "checks": {"db": "up"}}
