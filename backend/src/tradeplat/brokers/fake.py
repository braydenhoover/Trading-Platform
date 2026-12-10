"""In-memory broker for tests and the Phase 4 pipeline. Deterministic, no I/O.

Behaves like the ``Broker`` interface promises: idempotent ``client_order_id``,
long-only fills, and failures injected on demand. Tests drive time and fills.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from tradeplat.brokers.base import BrokerError, OrderNotCancelable, OrderRejected
from tradeplat.domain.market import (
    AccountSnapshot,
    Asset,
    BrokerSnapshot,
    DailyBar,
    IntradayBar,
    MarketSession,
    OrderActivity,
    Quote,
)
from tradeplat.domain.orders import OrderRequest, OrderStatus, OrderUpdate, Position
from tradeplat.domain.types import Side

MARKET_TZ = ZoneInfo("America/New_York")


@dataclass
class _Order:
    request: OrderRequest
    broker_order_id: str
    submitted_at: datetime
    status: OrderStatus = OrderStatus.ACCEPTED
    filled: Decimal = Decimal(0)
    fill_value: Decimal = Decimal(0)
    updated_at: datetime | None = None

    def update(self) -> OrderUpdate:
        avg = (self.fill_value / self.filled) if self.filled else None
        return OrderUpdate(
            client_order_id=self.request.client_order_id,
            broker_order_id=self.broker_order_id,
            status=self.status,
            filled_quantity=self.filled,
            average_fill_price=avg,
            reported_at=self.updated_at or self.submitted_at,
        )

    def activity(self) -> OrderActivity:
        r = self.request
        return OrderActivity(
            client_order_id=r.client_order_id,
            symbol=r.symbol,
            side=r.side,
            quantity=r.quantity,
            filled_quantity=self.filled,
            limit_price=r.limit_price,
            submitted_at=self.submitted_at,
            is_open=not self.status.is_terminal,
        )


class FakeBroker:
    actor = "broker:fake"

    def __init__(self, *, clock: Callable[[], datetime], cash: Decimal) -> None:
        self._clock = clock
        self.cash = cash
        # Equity at the previous close, as Alpaca's ``last_equity`` reports it.
        self.previous_close_equity: Decimal | None = cash
        self.positions: dict[str, tuple[Decimal, Decimal]] = {}  # symbol -> (qty, avg price)
        self.quotes: dict[str, Quote] = {}
        # Asset metadata by symbol. A symbol not listed reads as an active, tradable
        # Nasdaq common stock, so tests only list the assets they care about.
        self.assets: dict[str, Asset] = {}
        self.sessions: dict[date, MarketSession] = {}
        self.daily_bars: dict[str, list[DailyBar]] = {}
        self.intraday_bars: dict[str, list[IntradayBar]] = {}
        self._orders: dict[str, _Order] = {}
        self._next_id = 0
        # Failure injection: the next call to the named method raises this error.
        self.fail_next: dict[str, BrokerError] = {}
        # When set, submit_order records the order and then raises this error,
        # imitating a timeout after the broker accepted it.
        self.lose_next_submit_response: BrokerError | None = None

    def _maybe_fail(self, method: str) -> None:
        err = self.fail_next.pop(method, None)
        if err is not None:
            raise err

    # ---------- reads ----------

    def _mark(self, symbol: str) -> Decimal:
        q = self.quotes.get(symbol)
        if q is None:
            raise BrokerError(f"no quote for {symbol} to value the position")
        return q.midpoint

    def get_account(self) -> AccountSnapshot:
        self._maybe_fail("get_account")
        long_value = sum(
            (qty * self._mark(s) for s, (qty, _) in self.positions.items() if qty > 0),
            Decimal(0),
        )
        return AccountSnapshot(
            equity=self.cash + long_value,
            settled_cash=self.cash,
            long_market_value=long_value,
            previous_close_equity=self.previous_close_equity,
            as_of=self._clock(),
        )

    def get_broker_snapshot(self) -> BrokerSnapshot:
        self._maybe_fail("get_broker_snapshot")
        now = self._clock()
        today = now.astimezone(MARKET_TZ).date()
        midnight = datetime.combine(today, time(0), MARKET_TZ)
        orders = tuple(
            o.activity()
            for o in self._orders.values()
            if o.submitted_at >= midnight or not o.status.is_terminal
        )
        positions = tuple(
            Position(symbol=s, quantity=q, average_entry_price=avg, as_of=now)
            for s, (q, avg) in sorted(self.positions.items())
            if q != 0
        )
        return BrokerSnapshot(positions=positions, orders=orders, as_of=now)

    def get_asset(self, symbol: str) -> Asset:
        self._maybe_fail("get_asset")
        known = self.assets.get(symbol)
        if known is not None:
            return known.model_copy(update={"as_of": self._clock()})
        return Asset(
            symbol=symbol,
            name=f"{symbol} Inc. Common Stock",
            asset_class="us_equity",
            exchange="NASDAQ",
            status="active",
            tradable=True,
            as_of=self._clock(),
        )

    def get_quote(self, symbol: str) -> Quote:
        self._maybe_fail("get_quote")
        if symbol not in self.quotes:
            raise BrokerError(f"no quote for {symbol}")
        return self.quotes[symbol]

    def get_daily_bars(self, symbol: str, *, start: date, end: date) -> tuple[DailyBar, ...]:
        self._maybe_fail("get_daily_bars")
        bars = sorted(self.daily_bars.get(symbol, []), key=lambda b: b.session_date)
        return tuple(b for b in bars if start <= b.session_date <= end)

    def get_intraday_bars(
        self, symbol: str, *, minutes: int, start: datetime, end: datetime
    ) -> tuple[IntradayBar, ...]:
        self._maybe_fail("get_intraday_bars")
        bars = sorted(self.intraday_bars.get(symbol, []), key=lambda b: b.stamped_at)
        return tuple(b for b in bars if start <= b.stamped_at <= end)

    def get_session(self, day: date) -> MarketSession | None:
        self._maybe_fail("get_session")
        return self.sessions.get(day)

    def get_order(self, client_order_id: str) -> OrderUpdate | None:
        self._maybe_fail("get_order")
        o = self._orders.get(client_order_id)
        return None if o is None else o.update()

    # ---------- writes ----------

    def submit_order(self, request: OrderRequest) -> OrderUpdate:
        self._maybe_fail("submit_order")
        if request.client_order_id in self._orders:
            raise OrderRejected("client_order_id must be unique", code="duplicate")
        if request.side is Side.SELL:
            held = self.positions.get(request.symbol, (Decimal(0), Decimal(0)))[0]
            if request.quantity > held:
                raise OrderRejected("insufficient qty available for order", code="403")
        self._next_id += 1
        order = _Order(
            request=request,
            broker_order_id=f"fake-{self._next_id}",
            submitted_at=self._clock(),
        )
        self._orders[request.client_order_id] = order
        lost = self.lose_next_submit_response
        if lost is not None:
            self.lose_next_submit_response = None
            raise lost
        return order.update()

    def cancel_order(self, client_order_id: str) -> None:
        self._maybe_fail("cancel_order")
        o = self._orders.get(client_order_id)
        if o is None:
            raise OrderNotCancelable("no such order")
        if o.status.is_terminal:
            raise OrderNotCancelable(f"order is already {o.status.value}")
        o.status = OrderStatus.CANCELED
        o.updated_at = self._clock()

    def cancel_all_orders(self) -> None:
        self._maybe_fail("cancel_all_orders")
        for cid, o in self._orders.items():
            if not o.status.is_terminal:
                self.cancel_order(cid)

    # ---------- test controls ----------

    def fill(self, client_order_id: str, quantity: Decimal, price: Decimal) -> None:
        """Simulate an execution. Buys spend cash; sells reduce the position."""
        o = self._orders[client_order_id]
        if o.status.is_terminal:
            raise ValueError("cannot fill a closed order")
        if o.filled + quantity > o.request.quantity:
            raise ValueError("fill exceeds order quantity")
        r = o.request
        qty, avg = self.positions.get(r.symbol, (Decimal(0), Decimal(0)))
        if r.side is Side.BUY:
            new_qty = qty + quantity
            avg = (qty * avg + quantity * price) / new_qty
            self.cash -= quantity * price
        else:
            new_qty = qty - quantity
            self.cash += quantity * price
            if new_qty == 0:
                avg = Decimal(0)
        self.positions[r.symbol] = (new_qty, avg)
        o.filled += quantity
        o.fill_value += quantity * price
        o.status = OrderStatus.FILLED if o.filled == r.quantity else OrderStatus.PARTIALLY_FILLED
        o.updated_at = self._clock()

    def expire_open_orders(self) -> None:
        """End of day: open day orders expire."""
        for o in self._orders.values():
            if not o.status.is_terminal:
                o.status = OrderStatus.EXPIRED
                o.updated_at = self._clock()
