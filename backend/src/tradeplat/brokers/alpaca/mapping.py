"""Alpaca JSON -> domain values. Pure: no I/O.

Field meanings come from Alpaca's published OpenAPI specs (see docs/DECISIONS D-035):
  Trading API      https://docs.alpaca.markets/us/openapi/trading-api.json      (v2.0.1)
  Market Data API  https://docs.alpaca.markets/us/openapi/market-data-api.json  (v1.1)
Anything we do not expect raises ``BrokerDataError`` so callers fail closed.
Items marked UNVERIFIED are not stated by the spec and must be confirmed with
the read-only probe against the paper account before Phase 5.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from tradeplat.brokers.base import BrokerDataError
from tradeplat.domain.market import (
    AccountSnapshot,
    Asset,
    DailyBar,
    IntradayBar,
    MarketSession,
    OrderActivity,
    Quote,
)
from tradeplat.domain.orders import OrderStatus, OrderUpdate, Position

MARKET_TZ = ZoneInfo("America/New_York")

# Alpaca order statuses we accept for simple limit/day orders. Anything else
# (replaced, held, suspended, done_for_day, ...) is unexpected for this platform
# and raises, which blocks trading until a human looks (fail closed).
_STATUS = {
    "pending_new": OrderStatus.PENDING_NEW,
    "new": OrderStatus.ACCEPTED,
    "accepted": OrderStatus.ACCEPTED,
    "partially_filled": OrderStatus.PARTIALLY_FILLED,
    "filled": OrderStatus.FILLED,
    "pending_cancel": OrderStatus.PENDING_CANCEL,
    "canceled": OrderStatus.CANCELED,
    "expired": OrderStatus.EXPIRED,
    "rejected": OrderStatus.REJECTED,
}

_BLOCK_FLAGS = ("account_blocked", "trading_blocked", "trade_suspended_by_user")


def _get(obj: Mapping[str, Any], key: str) -> Any:
    if not isinstance(obj, Mapping) or key not in obj:
        raise BrokerDataError(f"missing field {key!r}")
    return obj[key]


def _validated[T](build: Callable[[], T], what: str) -> T:
    try:
        result = build()
    except ValidationError as e:
        # Field names only; ValidationError text can echo values.
        fields = sorted({".".join(str(p) for p in err["loc"]) for err in e.errors()})
        raise BrokerDataError(f"invalid {what}: {', '.join(fields)}") from None
    return result


def _dec(value: Any, key: str) -> Decimal:
    # Trading API sends money as strings; Market Data sends JSON numbers, which the
    # adapter parses as Decimal (never float); whole numbers in that JSON arrive as int.
    if isinstance(value, Decimal):
        return value
    # A whole-number price in Market Data JSON (e.g. "c": 601) parses as int, not
    # Decimal. int converts exactly; bool is an int subclass and is refused.
    if isinstance(value, int) and not isinstance(value, bool):
        return Decimal(value)
    if isinstance(value, str):
        try:
            return Decimal(value)
        except ArithmeticError:
            raise BrokerDataError(f"{key} is not a number") from None
    raise BrokerDataError(f"{key} has unexpected type {type(value).__name__}")


def parse_account(obj: Mapping[str, Any], *, as_of: datetime) -> AccountSnapshot:
    if _get(obj, "status") != "ACTIVE":
        raise BrokerDataError("account status is not ACTIVE")
    for flag in _BLOCK_FLAGS:
        if obj.get(flag) is not False:
            raise BrokerDataError(f"account flag {flag} is not false")
    if _get(obj, "currency") != "USD":
        raise BrokerDataError("account currency is not USD")
    cash = _dec(_get(obj, "cash"), "cash")
    non_marginable = _dec(_get(obj, "non_marginable_buying_power"), "non_marginable_buying_power")
    return _validated(
        lambda: AccountSnapshot(
            equity=_dec(_get(obj, "equity"), "equity"),
            # Alpaca has no "settled cash" field. The lower of cash and
            # non-marginable buying power is the conservative stand-in (D-036).
            settled_cash=min(cash, non_marginable),
            long_market_value=_dec(_get(obj, "long_market_value"), "long_market_value"),
            # "Equity as of previous trading day at 16:00:00 ET" (D-046, verify in P3-6).
            previous_close_equity=_dec(_get(obj, "last_equity"), "last_equity"),
            as_of=as_of,
        ),
        "account",
    )


def parse_asset(obj: Mapping[str, Any], *, symbol: str, as_of: datetime) -> Asset:
    """``GET /v2/assets/{symbol}`` (trading spec ``Assets`` schema). Values are passed
    through as sent; the risk engine judges them. Wrong types or symbol raise."""
    if _get(obj, "symbol") != symbol:
        raise BrokerDataError("asset is for a different symbol")
    tradable = _get(obj, "tradable")
    if not isinstance(tradable, bool):
        raise BrokerDataError("asset field 'tradable' is not a boolean")
    fields = {k: _get(obj, k) for k in ("name", "class", "exchange", "status")}
    for key, value in fields.items():
        if not isinstance(value, str):
            raise BrokerDataError(f"asset field {key!r} is not a string")
    return _validated(
        lambda: Asset(
            symbol=symbol,
            name=fields["name"],
            asset_class=fields["class"],
            exchange=fields["exchange"],
            status=fields["status"],
            tradable=tradable,
            as_of=as_of,
        ),
        "asset",
    )


def parse_position(obj: Mapping[str, Any], *, as_of: datetime) -> Position:
    if _get(obj, "asset_class") != "us_equity":
        raise BrokerDataError("position is not a US equity")
    side = _get(obj, "side")
    qty = abs(_dec(_get(obj, "qty"), "qty"))
    if side == "short":
        qty = -qty
    elif side != "long":
        raise BrokerDataError("position side is neither long nor short")
    return _validated(
        lambda: Position(
            symbol=_get(obj, "symbol"),
            quantity=qty,
            average_entry_price=_dec(_get(obj, "avg_entry_price"), "avg_entry_price"),
            as_of=as_of,
        ),
        "position",
    )


def _status(obj: Mapping[str, Any]) -> OrderStatus:
    raw = _get(obj, "status")
    if raw not in _STATUS:
        raise BrokerDataError(f"unexpected order status {raw!r}")
    return _STATUS[raw]


def _check_simple_limit(obj: Mapping[str, Any]) -> None:
    if _get(obj, "asset_class") != "us_equity":
        raise BrokerDataError("order is not a US equity")
    if _get(obj, "type") != "limit":
        raise BrokerDataError("order is not a limit order")
    if obj.get("order_class") not in ("simple", "", None):
        raise BrokerDataError("order is not a simple order")
    if _get(obj, "qty") is None:
        raise BrokerDataError("order has no share quantity (notional order)")


def _ts(value: Any, key: str) -> datetime:
    if not isinstance(value, str):
        raise BrokerDataError(f"{key} is not a timestamp")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise BrokerDataError(f"{key} is not a timestamp") from None
    if parsed.tzinfo is None:
        raise BrokerDataError(f"{key} has no time zone")
    return parsed.astimezone(UTC)


def parse_order_update(obj: Mapping[str, Any]) -> OrderUpdate:
    _check_simple_limit(obj)
    filled = _dec(_get(obj, "filled_qty"), "filled_qty")
    avg = obj.get("filled_avg_price")
    return _validated(
        lambda: OrderUpdate(
            client_order_id=_get(obj, "client_order_id"),
            broker_order_id=_get(obj, "id"),
            status=_status(obj),
            filled_quantity=filled,
            average_fill_price=None if avg is None else _dec(avg, "filled_avg_price"),
            reported_at=_ts(_get(obj, "updated_at"), "updated_at"),
        ),
        "order",
    )


def parse_order_activity(obj: Mapping[str, Any]) -> OrderActivity:
    _check_simple_limit(obj)
    limit = _get(obj, "limit_price")
    if limit is None:
        raise BrokerDataError("limit order has no limit price")
    # submitted_at may be null before the order reaches the venue (UNVERIFIED);
    # fall back to created_at so the order still counts toward today's limits.
    submitted = obj.get("submitted_at") or _get(obj, "created_at")
    return _validated(
        lambda: OrderActivity(
            client_order_id=_get(obj, "client_order_id"),
            symbol=_get(obj, "symbol"),
            side=_get(obj, "side"),
            quantity=_dec(_get(obj, "qty"), "qty"),
            filled_quantity=_dec(_get(obj, "filled_qty"), "filled_qty"),
            limit_price=_dec(limit, "limit_price"),
            submitted_at=_ts(submitted, "submitted_at"),
            is_open=not _status(obj).is_terminal,
        ),
        "order",
    )


def parse_snapshot_quote(obj: Mapping[str, Any], *, symbol: str) -> Quote:
    """``GET /v2/stocks/{symbol}/snapshot``: latestQuote and prevDailyBar."""
    if obj.get("symbol") not in (None, symbol):
        raise BrokerDataError("snapshot is for a different symbol")
    q = _get(obj, "latestQuote")
    prev = _get(obj, "prevDailyBar")
    return _validated(
        lambda: Quote(
            symbol=symbol,
            bid=_dec(_get(q, "bp"), "bp"),
            ask=_dec(_get(q, "ap"), "ap"),
            previous_close=_dec(_get(prev, "c"), "c"),
            as_of=_ts(_get(q, "t"), "t"),
        ),
        "quote",
    )


def parse_daily_bars(
    obj: Mapping[str, Any], *, symbol: str, start: date, end: date
) -> tuple[DailyBar, ...]:
    """``GET /v2/stocks/{symbol}/bars`` with ``timeframe=1Day``.

    The spec does not say which instant ``t`` names for a daily bar. Its option
    bar example uses midnight New York (``05:00Z``), so the bar's date is ``t``
    in New York time. UNVERIFIED for stocks: the probe checks that every bar
    lands on a weekday, which a UTC-midnight stamp would break (Monday -> Sunday).
    """
    if obj.get("symbol") not in (None, symbol):
        raise BrokerDataError("bars are for a different symbol")
    if obj.get("next_page_token") is not None:
        raise BrokerDataError("bars response is paged; refusing a partial view")
    raw = _get(obj, "bars")
    if raw is None:
        raw = []  # Alpaca may send null for an empty range
    if not isinstance(raw, list):
        raise BrokerDataError("bars is not a list")
    bars: list[DailyBar] = []
    for item in raw:
        day = _ts(_get(item, "t"), "t").astimezone(MARKET_TZ).date()
        close = _dec(_get(item, "c"), "c")

        def build(d: date = day, c: Decimal = close) -> DailyBar:
            return DailyBar(symbol=symbol, session_date=d, close=c)

        bars.append(_validated(build, "bar"))
    dates = [b.session_date for b in bars]
    if dates != sorted(set(dates)):
        raise BrokerDataError("bars are not in strictly increasing date order")
    if any(d < start or d > end for d in dates):
        raise BrokerDataError("bar outside the requested range")
    return tuple(bars)


def parse_intraday_bars(
    obj: Mapping[str, Any], *, symbol: str, start: datetime, end: datetime
) -> tuple[IntradayBar, ...]:
    """``GET /v2/stocks/{symbol}/bars`` with an intraday timeframe such as ``5Min``.

    The spec does not say whether ``t`` is the start or the end of the interval
    (UNVERIFIED). Callers treat a bar as complete only a full interval after ``t``,
    which is safe under either reading (D-053).
    """
    if obj.get("symbol") not in (None, symbol):
        raise BrokerDataError("bars are for a different symbol")
    if obj.get("next_page_token") is not None:
        raise BrokerDataError("bars response is paged; refusing a partial view")
    raw = _get(obj, "bars")
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise BrokerDataError("bars is not a list")
    bars: list[IntradayBar] = []
    for item in raw:
        stamped = _ts(_get(item, "t"), "t")
        close = _dec(_get(item, "c"), "c")

        def build(t: datetime = stamped, c: Decimal = close) -> IntradayBar:
            return IntradayBar(symbol=symbol, stamped_at=t, close=c)

        bars.append(_validated(build, "bar"))
    stamps = [b.stamped_at for b in bars]
    if stamps != sorted(set(stamps)):
        raise BrokerDataError("bars are not in strictly increasing time order")
    if any(t < start or t > end for t in stamps):
        raise BrokerDataError("bar outside the requested range")
    return tuple(bars)


def _hhmm(value: Any, key: str) -> time:
    if not isinstance(value, str):
        raise BrokerDataError(f"{key} is not HH:MM")
    try:
        return time.fromisoformat(value)
    except ValueError:
        raise BrokerDataError(f"{key} is not HH:MM") from None


def parse_calendar(days: Any, *, day: date, fetched_at: datetime) -> MarketSession | None:
    """``GET /v2/calendar``: ``open``/``close`` are New York local times (HH:MM)."""
    if not isinstance(days, list):
        raise BrokerDataError("calendar is not a list")
    matches = [d for d in days if isinstance(d, Mapping) and d.get("date") == day.isoformat()]
    if not matches:
        return None  # market closed that day
    if len(matches) > 1:
        raise BrokerDataError("calendar has duplicate entries for the day")
    entry = matches[0]
    open_local = datetime.combine(day, _hhmm(_get(entry, "open"), "open"), MARKET_TZ)
    close_local = datetime.combine(day, _hhmm(_get(entry, "close"), "close"), MARKET_TZ)
    return _validated(
        lambda: MarketSession(
            session_date=day,
            open_at=open_local,
            close_at=close_local,
            fetched_at=fetched_at,
        ),
        "calendar",
    )
