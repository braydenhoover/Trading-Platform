"""Phase 3: the Alpaca paper adapter maps documented responses exactly and fails closed.

No network: every request goes to an in-process mock transport serving the
doc-derived fixtures in tests/fixtures/alpaca (see its README).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx2
import pytest
from pydantic import SecretStr

from tradeplat.brokers import (
    BrokerAuthError,
    BrokerDataError,
    BrokerError,
    BrokerUnavailable,
    OrderNotCancelable,
    OrderRejected,
)
from tradeplat.brokers.alpaca import AlpacaPaperBroker, paper_broker_from_settings
from tradeplat.brokers.alpaca import adapter as adapter_mod
from tradeplat.config import Settings
from tradeplat.domain import OrderRequest, OrderStatus, Side

FIXTURES = Path(__file__).parent / "fixtures" / "alpaca"
NOW = datetime(2026, 12, 9, 15, 0, 5, tzinfo=UTC)
KEY_ID = "fake-key-id-for-tests"
SECRET = "fake-secret-for-tests"  # noqa: S105  # not a real credential
CID = "00000000-0000-4000-8000-000000000002"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


Handler = Callable[[httpx2.Request], httpx2.Response]


class Server:
    """Routes (method, path) to canned responses and records every request."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], Handler] = {}
        self.requests: list[httpx2.Request] = []

    def on(self, method: str, path: str, status: int = 200, body: Any = None) -> None:
        content = b"" if body is None else json.dumps(body).encode()
        self.routes[(method, path)] = lambda _r: httpx2.Response(status, content=content)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        route = self.routes.get((request.method, request.url.path))
        if route is None:
            return httpx2.Response(599, content=b"no route")
        return route(request)


@pytest.fixture
def server() -> Server:
    return Server()


def make(server: Server) -> AlpacaPaperBroker:
    return AlpacaPaperBroker(
        key_id=SecretStr(KEY_ID),
        secret_key=SecretStr(SECRET),
        clock=lambda: NOW,
        transport=httpx2.MockTransport(server.handle),
    )


def request() -> OrderRequest:
    return OrderRequest(
        client_order_id=CID,
        proposal_id=UUID(CID),
        symbol="AAPL",
        side=Side.BUY,
        quantity=Decimal("10"),
        limit_price=Decimal("187.25"),
    )


# ---------- paper lock and credentials ----------


def test_urls_are_paper_and_market_data_only() -> None:
    assert adapter_mod.PAPER_TRADING_URL == "https://paper-api.alpaca.markets"
    assert adapter_mod.MARKET_DATA_URL == "https://data.alpaca.markets"


def test_no_live_trading_url_anywhere_in_brokers() -> None:
    src = Path(adapter_mod.__file__).parents[1]
    for path in src.rglob("*.py"):
        assert "://api.alpaca.markets" not in path.read_text(), path


def test_requests_go_to_paper_with_auth_headers(server: Server) -> None:
    server.on("GET", "/v2/account", body=fixture("account.json"))
    make(server).get_account()
    req = server.requests[0]
    assert str(req.url) == "https://paper-api.alpaca.markets/v2/account"
    assert req.headers["APCA-API-KEY-ID"] == KEY_ID
    assert req.headers["APCA-API-SECRET-KEY"] == SECRET


def test_repr_hides_credentials(server: Server) -> None:
    b = make(server)
    assert KEY_ID not in repr(b)
    assert SECRET not in repr(b)


def test_empty_credentials_refused() -> None:
    with pytest.raises(BrokerAuthError):
        AlpacaPaperBroker(key_id=SecretStr(""), secret_key=SecretStr("x"))


def test_from_settings_requires_keys() -> None:
    with pytest.raises(BrokerAuthError, match="must be set"):
        paper_broker_from_settings(
            Settings(TRADING_MODE="paper", ALPACA_API_KEY_ID=None, ALPACA_API_SECRET_KEY=None)
        )


def test_401_is_auth_error_without_secrets(server: Server) -> None:
    server.on("GET", "/v2/account", 401, {"code": 40110000, "message": "request is not authorized"})
    with pytest.raises(BrokerAuthError) as e:
        make(server).get_account()
    assert SECRET not in str(e.value)
    assert KEY_ID not in str(e.value)


# ---------- account ----------


def test_account_maps_documented_fields(server: Server) -> None:
    server.on("GET", "/v2/account", body=fixture("account.json"))
    a = make(server).get_account()
    assert a.equity == Decimal("123346.11")
    assert a.previous_close_equity == Decimal("122011.09751111286868")
    assert a.long_market_value == Decimal("1259.61")
    # min(cash 122086.5, non_marginable_buying_power 122086.5)
    assert a.settled_cash == Decimal("122086.5")
    assert a.as_of == NOW


def test_margin_buying_power_is_never_used(server: Server) -> None:
    # Shape of the owner's paper account (P3-6): 4x margin, $400k buying power.
    body = {
        **fixture("account.json"),
        "multiplier": "4",
        "equity": "100000",
        "cash": "100000",
        "buying_power": "400000",
        "regt_buying_power": "200000",
        "non_marginable_buying_power": "100000",
        "long_market_value": "0",
        "last_equity": "100000",
    }
    server.on("GET", "/v2/account", body=body)
    assert make(server).get_account().settled_cash == Decimal("100000")


def test_settled_cash_is_the_lower_of_cash_and_non_marginable(server: Server) -> None:
    body = fixture("account.json")
    body["non_marginable_buying_power"] = "5000"
    server.on("GET", "/v2/account", body=body)
    assert make(server).get_account().settled_cash == Decimal("5000")


@pytest.mark.parametrize(
    "change",
    [
        {"status": "ACCOUNT_UPDATED"},
        {"trading_blocked": True},
        {"account_blocked": True},
        {"trade_suspended_by_user": True},
        {"currency": "EUR"},
        {"equity": "not-a-number"},
    ],
)
def test_unusable_account_fails_closed(server: Server, change: dict[str, Any]) -> None:
    server.on("GET", "/v2/account", body={**fixture("account.json"), **change})
    with pytest.raises(BrokerDataError):
        make(server).get_account()


def test_missing_field_fails_closed(server: Server) -> None:
    body = fixture("account.json")
    del body["long_market_value"]
    server.on("GET", "/v2/account", body=body)
    with pytest.raises(BrokerDataError, match="long_market_value"):
        make(server).get_account()


# ---------- positions and orders ----------


def _orders_route(server: Server, today: list[Any], open_: list[Any]) -> None:
    def handle(r: httpx2.Request) -> httpx2.Response:
        body = today if r.url.params["status"] == "all" else open_
        return httpx2.Response(200, content=json.dumps(body).encode())

    server.routes[("GET", "/v2/orders")] = handle


def test_broker_snapshot(server: Server) -> None:
    server.on("GET", "/v2/positions", body=fixture("positions.json"))
    filled = fixture("order_filled.json")
    old_open = {
        **fixture("order_accepted.json"),
        "client_order_id": "older-open",
        "id": "00000000-0000-4000-8000-0000000b0002",
        "submitted_at": "2026-12-08T16:00:00Z",
    }
    _orders_route(server, [filled], [old_open])
    snap = make(server).get_broker_snapshot()

    assert snap.as_of == NOW
    (p,) = snap.positions
    assert (p.symbol, p.quantity, p.average_entry_price) == (
        "AAPL",
        Decimal("10"),
        Decimal("180.50"),
    )
    by_id = {o.client_order_id: o for o in snap.orders}
    assert by_id[CID].is_open is False
    assert by_id[CID].filled_quantity == Decimal("10")
    assert by_id["older-open"].is_open is True

    today_req = next(r for r in server.requests if r.url.params.get("status") == "all")
    # Midnight New York (EST) on 2026-12-09 is 05:00 UTC.
    assert today_req.url.params["after"] == "2026-12-09T05:00:00Z"
    assert today_req.url.params["limit"] == "500"


def test_order_in_both_lists_counts_once(server: Server) -> None:
    server.on("GET", "/v2/positions", body=[])
    o = fixture("order_accepted.json")
    _orders_route(server, [o], [o])
    assert len(make(server).get_broker_snapshot().orders) == 1


def test_short_position_is_negative(server: Server) -> None:
    pos = fixture("positions.json")
    pos[0].update({"side": "short", "qty": "-10"})
    server.on("GET", "/v2/positions", body=pos)
    _orders_route(server, [], [])
    assert make(server).get_broker_snapshot().positions[0].quantity == Decimal("-10")


@pytest.mark.parametrize(
    "change",
    [
        {"status": "held"},
        {"status": "replaced"},
        {"status": "done_for_day"},
        {"type": "market", "limit_price": None},
        {"order_class": "bracket"},
        {"qty": None, "notional": "500"},
        {"asset_class": "crypto"},
    ],
)
def test_unexpected_orders_fail_closed(server: Server, change: dict[str, Any]) -> None:
    server.on("GET", "/v2/positions", body=[])
    _orders_route(server, [{**fixture("order_accepted.json"), **change}], [])
    with pytest.raises(BrokerDataError):
        make(server).get_broker_snapshot()


def test_non_equity_position_fails_closed(server: Server) -> None:
    pos = fixture("positions.json")
    pos[0]["asset_class"] = "us_option"
    server.on("GET", "/v2/positions", body=pos)
    _orders_route(server, [], [])
    with pytest.raises(BrokerDataError):
        make(server).get_broker_snapshot()


def test_full_order_page_is_refused(server: Server) -> None:
    server.on("GET", "/v2/positions", body=[])
    page = []
    for k in range(500):
        o = fixture("order_accepted.json")
        o["client_order_id"] = f"c{k}"
        page.append(o)
    _orders_route(server, page, [])
    with pytest.raises(BrokerDataError, match="page limit"):
        make(server).get_broker_snapshot()


# ---------- quote ----------


def test_quote_from_snapshot_is_exact_decimal(server: Server) -> None:
    server.on("GET", "/v2/stocks/AAPL/snapshot", body=fixture("snapshot_aapl.json"))
    q = make(server).get_quote("AAPL")
    assert (q.bid, q.ask, q.previous_close) == (
        Decimal("172.51"),
        Decimal("172.65"),
        Decimal("173.19"),
    )
    assert all(isinstance(v, Decimal) for v in (q.bid, q.ask, q.previous_close))
    assert q.as_of == datetime(2022, 8, 17, 10, 19, 30, 805564, tzinfo=UTC)
    req = server.requests[0]
    assert req.url.host == "data.alpaca.markets"
    assert req.url.params["feed"] == "iex"


# ---------- daily bars ----------

BARS_PATH = "/v2/stocks/SPY/bars"
BARS_START, BARS_END = date(2026, 12, 1), date(2026, 12, 8)


def test_daily_bars_use_new_york_dates_and_exact_decimals(server: Server) -> None:
    server.on("GET", BARS_PATH, body=fixture("bars_spy.json"))
    bars = make(server).get_daily_bars("SPY", start=BARS_START, end=BARS_END)
    assert [(b.session_date, b.close) for b in bars] == [
        (date(2026, 12, 7), Decimal("600.12")),
        (date(2026, 12, 8), Decimal("602.34")),
    ]
    params = server.requests[0].url.params
    assert server.requests[0].url.host == "data.alpaca.markets"
    assert (params["timeframe"], params["start"], params["end"], params["feed"]) == (
        "1Day",
        "2026-12-01",
        "2026-12-08",
        "iex",
    )
    assert params["adjustment"] == "split"


def test_whole_number_prices_parse_as_exact_decimals(server: Server) -> None:
    # Seen on the paper account 2026-12-09: Market Data sends "c": 601 for a whole price.
    body = fixture("bars_spy.json")
    body["bars"][0]["c"] = 601
    server.on("GET", BARS_PATH, body=body)
    bars = make(server).get_daily_bars("SPY", start=BARS_START, end=BARS_END)
    assert bars[0].close == Decimal(601)
    assert isinstance(bars[0].close, Decimal)
    snap = fixture("snapshot_aapl.json")
    snap["latestQuote"]["bp"] = 172
    server.on("GET", "/v2/stocks/AAPL/snapshot", body=snap)
    assert make(server).get_quote("AAPL").bid == Decimal(172)


def test_boolean_price_is_refused(server: Server) -> None:
    body = fixture("bars_spy.json")
    body["bars"][0]["c"] = True
    server.on("GET", BARS_PATH, body=body)
    with pytest.raises(BrokerDataError):
        make(server).get_daily_bars("SPY", start=BARS_START, end=BARS_END)


def test_daily_bars_null_list_is_empty(server: Server) -> None:
    server.on("GET", BARS_PATH, body={"bars": None, "next_page_token": None, "symbol": "SPY"})
    assert make(server).get_daily_bars("SPY", start=BARS_START, end=BARS_END) == ()


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b.update({"next_page_token": "more"}),  # partial view
        lambda b: b.update({"symbol": "QQQ"}),
        lambda b: b["bars"].reverse(),  # out of order
        lambda b: b["bars"].append(dict(b["bars"][-1])),  # duplicate day
        lambda b: b["bars"][0].update({"t": "2026-11-20T05:00:00Z"}),  # outside the range
        lambda b: b["bars"][0].update({"c": 0}),
        lambda b: b["bars"][0].pop("c"),
        lambda b: b["bars"][0].update({"t": "2026-12-07"}),  # no time zone
        lambda b: b.update({"bars": {"SPY": []}}),
    ],
)
def test_daily_bars_fail_closed(server: Server, mutate: Callable[[Any], None]) -> None:
    body = fixture("bars_spy.json")
    mutate(body)
    server.on("GET", BARS_PATH, body=body)
    with pytest.raises(BrokerDataError):
        make(server).get_daily_bars("SPY", start=BARS_START, end=BARS_END)


# ---------- intraday bars ----------

I_START = datetime(2026, 12, 9, 14, 30, tzinfo=UTC)
I_END = datetime(2026, 12, 9, 15, 0, 0, 900000, tzinfo=UTC)


def intraday_body() -> dict[str, Any]:
    return {
        "bars": [
            {
                "c": 600.1,
                "h": 600.2,
                "l": 599.9,
                "n": 10,
                "o": 600.0,
                "t": "2026-12-09T14:30:00Z",
                "v": 1000,
                "vw": 600.05,
            },
            {
                "c": 600.3,
                "h": 600.4,
                "l": 600.0,
                "n": 12,
                "o": 600.1,
                "t": "2026-12-09T14:35:00Z",
                "v": 1200,
                "vw": 600.2,
            },
        ],
        "next_page_token": None,
        "symbol": "SPY",
    }


def test_intraday_bars_request_and_decimals(server: Server) -> None:
    server.on("GET", BARS_PATH, body=intraday_body())
    bars = make(server).get_intraday_bars("SPY", minutes=5, start=I_START, end=I_END)
    assert [(b.stamped_at, b.close) for b in bars] == [
        (I_START, Decimal("600.1")),
        (I_START + timedelta(minutes=5), Decimal("600.3")),
    ]
    params = server.requests[0].url.params
    assert (params["timeframe"], params["start"], params["end"], params["feed"]) == (
        "5Min",
        "2026-12-09T14:30:00Z",
        "2026-12-09T15:00:00Z",
        "iex",
    )


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b.update({"next_page_token": "more"}),
        lambda b: b["bars"].reverse(),
        lambda b: b["bars"][0].update({"t": "2026-12-09T14:00:00Z"}),  # before start
        lambda b: b["bars"][0].update({"c": -1}),
        lambda b: b.update({"symbol": "QQQ"}),
    ],
)
def test_intraday_bars_fail_closed(server: Server, mutate: Callable[[Any], None]) -> None:
    body = intraday_body()
    mutate(body)
    server.on("GET", BARS_PATH, body=body)
    with pytest.raises(BrokerDataError):
        make(server).get_intraday_bars("SPY", minutes=5, start=I_START, end=I_END)


@pytest.mark.parametrize("minutes", [0, 60])
def test_intraday_bars_reject_bad_arguments(server: Server, minutes: int) -> None:
    with pytest.raises(BrokerDataError):
        make(server).get_intraday_bars("SPY", minutes=minutes, start=I_START, end=I_END)
    with pytest.raises(BrokerDataError):
        make(server).get_intraday_bars("SPY", minutes=5, start=I_END, end=I_START)
    assert server.requests == []


def test_decimal_parsing_keeps_every_digit(server: Server) -> None:
    # 0.1 as a float would be 0.1000000000000000055511151231257827...
    raw = json.dumps(fixture("snapshot_aapl.json")).replace("172.51", "172.1000000000000001")
    server.routes[("GET", "/v2/stocks/AAPL/snapshot")] = lambda _r: httpx2.Response(
        200, content=raw.encode()
    )
    assert make(server).get_quote("AAPL").bid == Decimal("172.1000000000000001")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s["latestQuote"].update({"bp": 0}),  # no bid
        lambda s: s["latestQuote"].update({"bp": 173, "ap": 172}),  # crossed
        lambda s: s.pop("prevDailyBar"),
        lambda s: s.update({"symbol": "MSFT"}),
        lambda s: s["latestQuote"].update({"t": "2022-08-17T10:19:30"}),  # no zone
    ],
)
def test_bad_quote_fails_closed(server: Server, mutate: Callable[[Any], Any]) -> None:
    snap = fixture("snapshot_aapl.json")
    mutate(snap)
    server.on("GET", "/v2/stocks/AAPL/snapshot", body=snap)
    with pytest.raises(BrokerDataError):
        make(server).get_quote("AAPL")


# ---------- calendar ----------


def test_session_converts_new_york_times(server: Server) -> None:
    server.on("GET", "/v2/calendar", body=fixture("calendar.json"))
    s = make(server).get_session(date(2026, 12, 9))
    assert s is not None
    assert s.open_at == datetime(2026, 12, 9, 14, 30, tzinfo=UTC)
    assert s.close_at == datetime(2026, 12, 9, 21, 0, tzinfo=UTC)
    assert s.fetched_at == NOW
    assert server.requests[0].url.params["start"] == "2026-12-09"


def test_early_close_and_dst(server: Server) -> None:
    server.on(
        "GET",
        "/v2/calendar",
        body=[{**fixture("calendar.json")[0], "date": "2026-07-02", "close": "13:00"}],
    )
    s = make(server).get_session(date(2026, 7, 2))
    assert s is not None
    assert s.close_at == datetime(2026, 7, 2, 17, 0, tzinfo=UTC)  # EDT


def test_holiday_is_none(server: Server) -> None:
    server.on("GET", "/v2/calendar", body=[])
    assert make(server).get_session(date(2026, 12, 25)) is None


# ---------- submit ----------


def test_submit_sends_exactly_a_limit_day_order(server: Server) -> None:
    server.on("POST", "/v2/orders", body=fixture("order_accepted.json"))
    u = make(server).submit_order(request())
    sent = json.loads(server.requests[0].content)
    assert sent == {
        "symbol": "AAPL",
        "qty": "10",
        "side": "buy",
        "type": "limit",
        "time_in_force": "day",
        "limit_price": "187.25",
        "client_order_id": CID,
        "order_class": "simple",
        "extended_hours": False,
    }
    assert u.status is OrderStatus.ACCEPTED
    assert u.client_order_id == CID
    assert u.broker_order_id == "00000000-0000-4000-8000-0000000b0001"


@pytest.mark.parametrize("status", [403, 422])
def test_documented_refusals_are_rejections(server: Server, status: int) -> None:
    server.on(
        "POST", "/v2/orders", status, {"code": 40310000, "message": "insufficient buying power"}
    )
    with pytest.raises(OrderRejected, match="insufficient buying power") as e:
        make(server).submit_order(request())
    assert e.value.code == "40310000"


@pytest.mark.parametrize("status", [400, 404, 409, 429, 500, 503])
def test_other_failures_are_unknown_outcomes(server: Server, status: int) -> None:
    server.on("POST", "/v2/orders", status, {"code": 1, "message": "x"})
    with pytest.raises(BrokerUnavailable):
        make(server).submit_order(request())


def test_timeout_is_unknown_outcome(server: Server) -> None:
    def boom(r: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("timed out", request=r)

    server.routes[("POST", "/v2/orders")] = boom
    with pytest.raises(BrokerUnavailable):
        make(server).submit_order(request())


def test_echo_of_a_different_client_order_id_fails(server: Server) -> None:
    body = {**fixture("order_accepted.json"), "client_order_id": "someone-else"}
    server.on("POST", "/v2/orders", body=body)
    with pytest.raises(BrokerDataError):
        make(server).submit_order(request())


def test_non_json_response_fails_closed(server: Server) -> None:
    server.routes[("GET", "/v2/account")] = lambda _r: httpx2.Response(200, content=b"<html>")
    with pytest.raises(BrokerDataError):
        make(server).get_account()


# ---------- get and cancel ----------


def test_get_order_by_client_id(server: Server) -> None:
    server.on("GET", "/v2/orders:by_client_order_id", body=fixture("order_filled.json"))
    u = make(server).get_order(CID)
    assert u is not None
    assert (u.status, u.filled_quantity, u.average_fill_price) == (
        OrderStatus.FILLED,
        Decimal("10"),
        Decimal("187.21"),
    )
    assert server.requests[0].url.params["client_order_id"] == CID


def test_get_unknown_order_is_none(server: Server) -> None:
    server.on(
        "GET", "/v2/orders:by_client_order_id", 404, {"code": 40410000, "message": "not found"}
    )
    assert make(server).get_order("nope") is None


def test_cancel_open_order(server: Server) -> None:
    server.on("GET", "/v2/orders:by_client_order_id", body=fixture("order_accepted.json"))
    server.on("DELETE", "/v2/orders/00000000-0000-4000-8000-0000000b0001", 204)
    make(server).cancel_order(CID)
    assert server.requests[-1].method == "DELETE"


def test_cancel_filled_order_is_not_cancelable(server: Server) -> None:
    server.on("GET", "/v2/orders:by_client_order_id", body=fixture("order_filled.json"))
    with pytest.raises(OrderNotCancelable):
        make(server).cancel_order(CID)
    assert all(r.method == "GET" for r in server.requests)


def test_cancel_refused_by_broker(server: Server) -> None:
    server.on("GET", "/v2/orders:by_client_order_id", body=fixture("order_accepted.json"))
    server.on(
        "DELETE",
        "/v2/orders/00000000-0000-4000-8000-0000000b0001",
        422,
        {"code": 1, "message": "x"},
    )
    with pytest.raises(OrderNotCancelable):
        make(server).cancel_order(CID)


def test_cancel_all(server: Server) -> None:
    server.on("DELETE", "/v2/orders", 207, [{"id": "a", "status": 200}, {"id": "b", "status": 204}])
    make(server).cancel_all_orders()


def test_cancel_all_partial_failure_raises(server: Server) -> None:
    server.on("DELETE", "/v2/orders", 207, [{"id": "a", "status": 200}, {"id": "b", "status": 500}])
    with pytest.raises(BrokerError, match="1 orders were not canceled"):
        make(server).cancel_all_orders()


def test_clock_is_injected(server: Server) -> None:
    later = NOW + timedelta(hours=1)
    server.on("GET", "/v2/account", body=fixture("account.json"))
    b = AlpacaPaperBroker(
        key_id=SecretStr(KEY_ID),
        secret_key=SecretStr(SECRET),
        clock=lambda: later,
        transport=httpx2.MockTransport(server.handle),
    )
    assert b.get_account().as_of == later


# ---------- assets (instrument rule, D-058) ----------


def test_asset_maps_the_documented_example(server: Server) -> None:
    server.on("GET", "/v2/assets/AAPL", body=fixture("asset_aapl.json"))
    a = make(server).get_asset("AAPL")
    assert (a.symbol, a.name, a.asset_class, a.exchange, a.status, a.tradable, a.as_of) == (
        "AAPL",
        "Apple Inc. Common Stock",
        "us_equity",
        "NASDAQ",
        "active",
        True,
        NOW,
    )


@pytest.mark.parametrize(
    "change",
    [
        {"symbol": "MSFT"},
        {"tradable": "true"},
        {"exchange": None},
        {"class": 1},
        {"name": ""},
    ],
)
def test_unexpected_asset_fails_closed(server: Server, change: dict[str, Any]) -> None:
    server.on("GET", "/v2/assets/AAPL", body={**fixture("asset_aapl.json"), **change})
    with pytest.raises(BrokerDataError):
        make(server).get_asset("AAPL")


@pytest.mark.parametrize("missing", ["symbol", "name", "class", "exchange", "status", "tradable"])
def test_asset_missing_field_fails_closed(server: Server, missing: str) -> None:
    body = {k: v for k, v in fixture("asset_aapl.json").items() if k != missing}
    server.on("GET", "/v2/assets/AAPL", body=body)
    with pytest.raises(BrokerDataError):
        make(server).get_asset("AAPL")


def test_unknown_asset_is_a_broker_error(server: Server) -> None:
    server.on("GET", "/v2/assets/ZZZZ", status=404, body={"code": 40410000, "message": "nope"})
    with pytest.raises(BrokerError):
        make(server).get_asset("ZZZZ")
