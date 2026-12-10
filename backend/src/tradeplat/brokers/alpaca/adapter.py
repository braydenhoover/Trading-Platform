"""Alpaca paper-trading adapter.

Paper only: the trading URL is a constant and there is no way to point this
adapter at Alpaca's live API (D-001). Credentials arrive as ``SecretStr`` and are
unwrapped only into request headers; they never appear in errors or logs.

JSON is parsed with ``parse_float=Decimal`` so market-data prices (JSON numbers)
never become floats.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any, Final, Literal

import httpx2
from pydantic import SecretStr, ValidationError

from tradeplat.brokers.alpaca.mapping import (
    MARKET_TZ,
    parse_account,
    parse_asset,
    parse_calendar,
    parse_daily_bars,
    parse_intraday_bars,
    parse_order_activity,
    parse_order_update,
    parse_position,
    parse_snapshot_quote,
)
from tradeplat.brokers.base import (
    BrokerAuthError,
    BrokerDataError,
    BrokerError,
    BrokerUnavailable,
    OrderNotCancelable,
    OrderRejected,
)
from tradeplat.config import Settings
from tradeplat.domain.market import (
    AccountSnapshot,
    Asset,
    BrokerSnapshot,
    DailyBar,
    IntradayBar,
    MarketSession,
    Quote,
)
from tradeplat.domain.orders import OrderRequest, OrderUpdate
from tradeplat.domain.types import Symbol

PAPER_TRADING_URL: Final = "https://paper-api.alpaca.markets"
MARKET_DATA_URL: Final = "https://data.alpaca.markets"

# Alpaca's documented maximum page size for GET /v2/orders.
_ORDERS_PAGE_LIMIT: Final = 500

Clock = Callable[[], datetime]


class _HTTPStatusError(BrokerError):
    """A 4xx answer other than 401/429. ``status`` lets callers map it precisely."""

    def __init__(self, message: str, *, status: int, code: str | None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


Feed = Literal["iex", "sip"]


def _utc_now() -> datetime:
    return datetime.now(UTC)


class AlpacaPaperBroker:
    actor: Final = "broker:alpaca_paper"

    def __init__(
        self,
        *,
        key_id: SecretStr,
        secret_key: SecretStr,
        feed: Feed = "iex",
        clock: Clock = _utc_now,
        timeout_seconds: float = 10.0,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        if not key_id.get_secret_value() or not secret_key.get_secret_value():
            raise BrokerAuthError("Alpaca key id and secret are required")
        headers = {
            "APCA-API-KEY-ID": key_id.get_secret_value(),
            "APCA-API-SECRET-KEY": secret_key.get_secret_value(),
            "Accept": "application/json",
        }
        timeout = httpx2.Timeout(timeout_seconds)
        self._trading = httpx2.Client(
            base_url=PAPER_TRADING_URL, headers=headers, timeout=timeout, transport=transport
        )
        self._data = httpx2.Client(
            base_url=MARKET_DATA_URL, headers=headers, timeout=timeout, transport=transport
        )
        self._feed = feed
        self._clock = clock

    def __repr__(self) -> str:
        return f"AlpacaPaperBroker(feed={self._feed!r})"

    def close(self) -> None:
        self._trading.close()
        self._data.close()

    # ---------- HTTP ----------

    def _call(
        self,
        client: httpx2.Client,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        ok: tuple[int, ...] = (200,),
    ) -> httpx2.Response:
        try:
            resp = client.request(method, path, params=params, json=body)
        except httpx2.HTTPError as e:
            raise BrokerUnavailable(f"{method} {path}: {type(e).__name__}") from None
        if resp.status_code in ok:
            return resp
        if resp.status_code == 401:
            raise BrokerAuthError(f"{method} {path}: credentials refused")
        if resp.status_code == 429 or resp.status_code >= 500:
            raise BrokerUnavailable(f"{method} {path}: HTTP {resp.status_code}")
        code, message = _error_body(resp)
        raise _HTTPStatusError(
            f"{method} {path}: HTTP {resp.status_code} code={code} {message}".rstrip(),
            status=resp.status_code,
            code=code,
        )

    @staticmethod
    def _json(resp: httpx2.Response) -> Any:
        try:
            return json.loads(resp.content, parse_float=Decimal)
        except ValueError:
            raise BrokerDataError("response is not JSON") from None

    def _get(self, client: httpx2.Client, path: str, params: dict[str, str] | None = None) -> Any:
        return self._json(self._call(client, "GET", path, params=params))

    # ---------- reads ----------

    def get_account(self) -> AccountSnapshot:
        obj = self._get(self._trading, "/v2/account")
        return parse_account(obj, as_of=self._clock())

    def _orders(self, params: dict[str, str]) -> list[Any]:
        page = self._get(self._trading, "/v2/orders", {**params, "limit": str(_ORDERS_PAGE_LIMIT)})
        if not isinstance(page, list):
            raise BrokerDataError("orders response is not a list")
        if len(page) >= _ORDERS_PAGE_LIMIT:
            # Could be truncated. Policy allows 20 orders a day, so this is never normal.
            raise BrokerDataError("order list hit the page limit; refusing a partial view")
        return page

    def get_broker_snapshot(self) -> BrokerSnapshot:
        now = self._clock()
        midnight_ny = datetime.combine(now.astimezone(MARKET_TZ).date(), time(0), MARKET_TZ)
        after = (midnight_ny.astimezone(UTC)).isoformat().replace("+00:00", "Z")
        positions = self._get(self._trading, "/v2/positions")
        if not isinstance(positions, list):
            raise BrokerDataError("positions response is not a list")
        today = self._orders({"status": "all", "after": after, "direction": "asc"})
        still_open = self._orders({"status": "open", "direction": "asc"})
        by_id: dict[str, Any] = {}
        for o in [*today, *still_open]:
            by_id[str(_field(o, "client_order_id"))] = o
        try:
            return BrokerSnapshot(
                positions=tuple(parse_position(p, as_of=now) for p in positions),
                orders=tuple(parse_order_activity(o) for o in by_id.values()),
                as_of=now,
            )
        except ValidationError:
            # Duplicate symbols or ids across the lists the broker returned.
            raise BrokerDataError("inconsistent positions or orders") from None

    def get_asset(self, symbol: Symbol) -> Asset:
        obj = self._get(self._trading, f"/v2/assets/{symbol}")
        return parse_asset(obj, symbol=symbol, as_of=self._clock())

    def get_quote(self, symbol: Symbol) -> Quote:
        obj = self._get(self._data, f"/v2/stocks/{symbol}/snapshot", {"feed": self._feed})
        return parse_snapshot_quote(obj, symbol=symbol)

    def get_daily_bars(self, symbol: Symbol, *, start: date, end: date) -> tuple[DailyBar, ...]:
        if end < start:
            raise BrokerDataError("end is before start")
        obj = self._get(
            self._data,
            f"/v2/stocks/{symbol}/bars",
            {
                "timeframe": "1Day",
                # Start and end are inclusive and accept YYYY-MM-DD (market-data spec v1.1).
                "start": start.isoformat(),
                "end": end.isoformat(),
                "adjustment": "split",
                "feed": self._feed,
                "sort": "asc",
                "limit": "1000",
            },
        )
        return parse_daily_bars(obj, symbol=symbol, start=start, end=end)

    def get_intraday_bars(
        self, symbol: Symbol, *, minutes: int, start: datetime, end: datetime
    ) -> tuple[IntradayBar, ...]:
        if not 1 <= minutes <= 59:
            raise BrokerDataError("intraday bars must be 1 to 59 minutes")
        if start.tzinfo is None or end.tzinfo is None or end < start:
            raise BrokerDataError("start and end must be aware, with start <= end")
        start, end = start.replace(microsecond=0), end.replace(microsecond=0)
        obj = self._get(
            self._data,
            f"/v2/stocks/{symbol}/bars",
            {
                "timeframe": f"{minutes}Min",
                "start": _rfc3339(start),
                "end": _rfc3339(end),
                "adjustment": "split",
                "feed": self._feed,
                "sort": "asc",
                "limit": "10000",  # spec maximum; several days of extended-hours bars fit
            },
        )
        return parse_intraday_bars(obj, symbol=symbol, start=start, end=end)

    def get_session(self, day: date) -> MarketSession | None:
        fetched_at = self._clock()
        # The spec types start/end as date-time; plain YYYY-MM-DD was confirmed
        # against the paper account on 2026-12-09 (P3-6).
        days = self._get(
            self._trading, "/v2/calendar", {"start": day.isoformat(), "end": day.isoformat()}
        )
        return parse_calendar(days, day=day, fetched_at=fetched_at)

    def get_order(self, client_order_id: str) -> OrderUpdate | None:
        resp = self._call(
            self._trading,
            "GET",
            "/v2/orders:by_client_order_id",
            params={"client_order_id": client_order_id},
            # The spec documents only 200; 404 for an unknown id was confirmed
            # against the paper account on 2026-12-09 (P3-6).
            ok=(200, 404),
        )
        if resp.status_code == 404:
            return None
        return parse_order_update(self._json(resp))

    # ---------- writes ----------

    def submit_order(self, request: OrderRequest) -> OrderUpdate:
        body = {
            "symbol": request.symbol,
            "qty": str(request.quantity),
            "side": request.side.value,
            "type": request.order_type,
            "time_in_force": request.time_in_force,
            "limit_price": str(request.limit_price),
            "client_order_id": request.client_order_id,
            "order_class": "simple",
            "extended_hours": False,
        }
        try:
            resp = self._call(self._trading, "POST", "/v2/orders", body=body)
        except _HTTPStatusError as e:
            # 403 and 422 are Alpaca's documented refusals. Any other 4xx is treated
            # as an unknown outcome, so the caller looks the order up.
            if e.status in (403, 422):
                raise OrderRejected(str(e), code=e.code) from None
            raise BrokerUnavailable(str(e)) from None
        update = parse_order_update(self._json(resp))
        if update.client_order_id != request.client_order_id:
            raise BrokerDataError("broker echoed a different client_order_id")
        return update

    def cancel_order(self, client_order_id: str) -> None:
        current = self.get_order(client_order_id)
        if current is None:
            raise OrderNotCancelable("no such order")
        if current.status.is_terminal:
            raise OrderNotCancelable(f"order is already {current.status.value}")
        if current.broker_order_id is None:
            raise BrokerDataError("order has no broker id")
        try:
            self._call(
                self._trading, "DELETE", f"/v2/orders/{current.broker_order_id}", ok=(200, 204)
            )
        except _HTTPStatusError as e:
            if e.status == 422:  # documented: "The order status is not cancelable."
                raise OrderNotCancelable("broker says the order is not cancelable") from None
            raise

    def cancel_all_orders(self) -> None:
        resp = self._call(self._trading, "DELETE", "/v2/orders", ok=(200, 207))
        results = self._json(resp)
        if not isinstance(results, list):
            raise BrokerDataError("cancel-all response is not a list")
        failed = [r for r in results if not (isinstance(r, dict) and r.get("status") in (200, 204))]
        if failed:
            raise BrokerError(f"{len(failed)} orders were not canceled")


def _rfc3339(t: datetime) -> str:
    return t.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _field(obj: Any, key: str) -> Any:
    if not isinstance(obj, dict) or key not in obj:
        raise BrokerDataError(f"missing field {key!r}")
    return obj[key]


def _error_body(resp: httpx2.Response) -> tuple[str | None, str]:
    """Alpaca errors are {"code": int, "message": str}. Keep the message short."""
    try:
        obj = json.loads(resp.content, parse_float=Decimal)
    except ValueError:
        return None, ""
    if not isinstance(obj, dict):
        return None, ""
    code = obj.get("code")
    message = obj.get("message")
    return (
        None if code is None else str(code),
        message[:200] if isinstance(message, str) else "",
    )


def paper_broker_from_settings(settings: Settings) -> AlpacaPaperBroker:
    """Build the adapter from env-only settings. Refuses anything but paper mode."""
    if settings.TRADING_MODE != "paper":  # unreachable while the Literal holds; belt and braces
        raise BrokerAuthError("the Alpaca adapter runs in paper mode only")
    if settings.ALPACA_API_KEY_ID is None or settings.ALPACA_API_SECRET_KEY is None:
        raise BrokerAuthError("ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY must be set")
    return AlpacaPaperBroker(
        key_id=settings.ALPACA_API_KEY_ID, secret_key=settings.ALPACA_API_SECRET_KEY
    )
