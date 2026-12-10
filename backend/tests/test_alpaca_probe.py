"""P3-6: the paper-account probe is read-only and never prints secrets or ids."""

from __future__ import annotations

import io
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tradeplat.brokers.alpaca import probe

FIXTURES = Path(__file__).parent / "fixtures" / "alpaca"
KEY_ID = "fake-probe-key-id"
SECRET = "fake-probe-secret"  # noqa: S105  # not a real credential


def fx(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


def bars_between(start: str, end: str, hour_utc: int = 5) -> dict[str, Any]:
    """One bar per weekday, stamped like the spec's daily-bar example (midnight ET)."""
    day, last = date.fromisoformat(start), date.fromisoformat(end)
    bars = []
    while day <= last:
        if day.weekday() < 5:
            bars.append(
                {
                    "t": f"{day.isoformat()}T{hour_utc:02d}:00:00Z",
                    "o": 600,
                    "h": 601,
                    "l": 599,
                    "c": 600.5,
                    "v": 1000,
                    "n": 10,
                    "vw": 600.2,
                }
            )
        day += timedelta(days=1)
    return {"bars": bars, "symbol": "SPY", "next_page_token": None}


def handler(sent: list[httpx2.Request], order_lookup_status: int = 404) -> Any:
    def handle(r: httpx2.Request) -> httpx2.Response:
        sent.append(r)
        path = r.url.path
        body: Any
        status = 200
        if path == "/v2/account":
            body = fx("account.json")
        elif path == "/v2/positions":
            body = fx("positions.json")
        elif path == "/v2/orders":
            body = [fx("order_accepted.json")]
        elif path.startswith("/v2/assets/"):
            sym = path.rsplit("/", 1)[1]
            body = {**fx("asset_aapl.json"), "symbol": sym}
        elif path.endswith("/snapshot"):
            body = {**fx("snapshot_aapl.json"), "symbol": "SPY"}
        elif path.endswith("/bars") and r.url.params["timeframe"] == "5Min":
            # One bar halfway through the requested range, whatever time the test runs.
            lo = datetime.fromisoformat(r.url.params["start"])
            hi = datetime.fromisoformat(r.url.params["end"])
            mid = (lo + (hi - lo) / 2).replace(second=0, microsecond=0)
            body = {
                "bars": [
                    {
                        "t": mid.isoformat().replace("+00:00", "Z"),
                        "c": 600.1,
                        "o": 600,
                        "h": 601,
                        "l": 599,
                        "v": 10,
                        "n": 1,
                        "vw": 600,
                    },
                ],
                "symbol": "SPY",
                "next_page_token": None,
            }
        elif path.endswith("/bars"):
            body = bars_between(r.url.params["start"], r.url.params["end"])
        elif path == "/v2/calendar":
            body = []  # pretend today is a holiday
        elif path == "/v2/clock":
            body = {
                "is_open": False,
                "timestamp": "2026-12-09T12:00:00-05:00",
                "next_open": "2026-12-10T09:30:00-05:00",
                "next_close": "2026-12-10T16:00:00-05:00",
            }
        elif path == "/v2/orders:by_client_order_id":
            status, body = (
                order_lookup_status,
                (
                    {"code": 40410000, "message": "order not found"}
                    if order_lookup_status == 404
                    else fx("order_accepted.json")
                ),
            )
        else:
            status, body = 599, {}
        return httpx2.Response(status, content=json.dumps(body).encode())

    return handle


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for n in ("ALPACA_API_KEY_ID", "ALPACA_API_SECRET_KEY"):
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("APCA_API_KEY_ID", KEY_ID)
    monkeypatch.setenv("APCA_API_SECRET_KEY", SECRET)


def test_probe_passes_reads_only_and_hides_secrets(keys: None, tmp_path: Path) -> None:
    sent: list[httpx2.Request] = []
    out = io.StringIO()
    code = probe.main(
        ["--record", str(tmp_path)], out=out, transport=httpx2.MockTransport(handler(sent))
    )
    text = out.getvalue()
    assert code == 0, text
    assert "All checks passed." in text
    assert {r.method for r in sent} == {"GET"}
    for secret in (KEY_ID, SECRET, "PALPACA", "PA_FIXTURE", "1d9eed04"):
        assert secret not in text
    recorded = "".join(p.read_text() for p in tmp_path.glob("*.json"))
    assert {p.name for p in tmp_path.glob("*.json")} >= {"account.json", "clock.json"}
    for leaked in (KEY_ID, SECRET, "PA_FIXTURE_000", "00000000-0000-4000-8000-0000000b0001"):
        assert leaked not in recorded
    assert '"account_number": "REDACTED"' in recorded


def test_probe_fails_when_unknown_order_is_not_404(keys: None) -> None:
    out = io.StringIO()
    code = probe.main(
        [], out=out, transport=httpx2.MockTransport(handler([], order_lookup_status=200))
    )
    assert code == 1
    assert "[FAIL] unknown client_order_id" in out.getvalue()


def test_probe_fails_when_clock_open_but_no_session(keys: None) -> None:
    sent: list[httpx2.Request] = []
    base = handler(sent)

    def handle(r: httpx2.Request) -> httpx2.Response:
        if r.url.path == "/v2/clock":
            return httpx2.Response(200, content=b'{"is_open": true}')
        return base(r)  # type: ignore[no-any-return]

    out = io.StringIO()
    assert probe.main([], out=out, transport=httpx2.MockTransport(handle)) == 1
    assert "[FAIL] calendar" in out.getvalue()


def test_probe_fails_when_daily_bars_land_on_weekends(keys: None) -> None:
    base = handler([])

    def handle(r: httpx2.Request) -> httpx2.Response:
        if r.url.path.endswith("/bars") and r.url.params["timeframe"] == "1Day":
            # Stamped at UTC midnight of the previous day: Monday's bar reads as Sunday.
            body = bars_between(r.url.params["start"], r.url.params["end"])
            for b in body["bars"]:
                d = date.fromisoformat(b["t"][:10]) - timedelta(days=1)
                b["t"] = f"{d.isoformat()}T23:00:00-05:00"
            return httpx2.Response(200, content=json.dumps(body).encode())
        return base(r)  # type: ignore[no-any-return]

    out = io.StringIO()
    assert probe.main([], out=out, transport=httpx2.MockTransport(handle)) == 1
    assert "[FAIL] daily bars" in out.getvalue()


def test_probe_without_keys_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    for n in (
        "ALPACA_API_KEY_ID",
        "ALPACA_API_SECRET_KEY",
        "APCA_API_KEY_ID",
        "APCA_API_SECRET_KEY",
    ):
        monkeypatch.delenv(n, raising=False)
    out = io.StringIO()
    assert probe.main([], out=out) == 2
    assert "not found" in out.getvalue()
