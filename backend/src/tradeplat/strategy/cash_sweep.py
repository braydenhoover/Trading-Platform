"""Cash sweep: park spare cash in SGOV, sell it to fund trades (D-057).

SGOV holds 0-3 month US Treasury bills, so it pays roughly money-market interest
and can be sold any minute the market is open. Each call proposes at most one
SGOV order, toward a target:

    room   = gross cap - other long holdings - open buys - core still to buy - reserve
    target = clamp(room, 0, sweep cap)

``reserve`` (one full order) is left free so momentum can always buy at once;
after it does, the sweep sells SGOV to restore the reserve. ``core still to buy``
is subtracted so the sweep never takes room the long-term core needs. A move is
made only when it is at least ``min_trade``, so small wiggles cause no orders.

Fails closed: no trade if any core quote or the SGOV quote is missing or stale.
Pure: Decimal only, no clock, network or database.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import ROUND_DOWN, ROUND_UP, Decimal

from tradeplat.domain.market import AccountSnapshot, BrokerSnapshot, MarketSession, Quote
from tradeplat.domain.types import Side
from tradeplat.strategy.momentum import MARKET_TZ, SymbolIntent
from tradeplat.strategy.spy_trend import Intent

CASH_SWEEP = "strategy:cash_sweep"
SWEEP_SYMBOL = "SGOV"
CENT = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class SweepParams:
    # The runner fills these from the risk limits.
    cap_pct_equity: Decimal
    cap_notional: Decimal
    order_pct_equity: Decimal
    order_notional: Decimal
    max_gross_pct_equity: Decimal
    max_orders_per_day: int
    max_buys_per_day: int
    max_open_orders: int
    symbol: str = SWEEP_SYMBOL
    sizing_factor: Decimal = Decimal("0.9")
    min_trade: Decimal = Decimal("1000")
    max_spread: Decimal = Decimal("0.002")
    max_quote_age: timedelta = timedelta(seconds=5)
    spacing: timedelta = timedelta(minutes=2)
    start_et: time = time(9, 45)
    no_trades_before_close: timedelta = timedelta(minutes=30)


@dataclass(frozen=True, slots=True)
class SweepView:
    now: datetime
    session: MarketSession | None
    account: AccountSnapshot
    snapshot: BrokerSnapshot
    quotes: dict[str, Quote]
    # Dollars the long-term core still has to buy; None if it is unknown.
    core_shortfall: Decimal | None
    paused: frozenset[str] = frozenset()


def _usable(q: Quote | None, symbol: str, now: datetime, p: SweepParams) -> Quote | None:
    if q is None or q.symbol != symbol:
        return None
    if not (timedelta(0) <= now - q.as_of <= p.max_quote_age):
        return None
    if (q.ask - q.bid) / q.midpoint > p.max_spread:
        return None
    return q


def target(view: SweepView, p: SweepParams, sgov_value: Decimal) -> Decimal | None:
    """Dollar amount of SGOV to hold now, or None if unknown (fail closed)."""
    if view.core_shortfall is None:
        return None
    equity = view.account.equity
    open_buys = sum(
        (
            o.remaining_quantity * o.limit_price
            for o in view.snapshot.orders
            if o.is_open and o.side is Side.BUY and o.symbol != p.symbol
        ),
        Decimal(0),
    )
    reserve = min(equity * p.order_pct_equity, p.order_notional)
    other_long = view.account.long_market_value - sgov_value
    room = equity * p.max_gross_pct_equity - other_long - open_buys - view.core_shortfall - reserve
    cap = min(equity * p.cap_pct_equity, p.cap_notional)
    return max(Decimal(0), min(room, cap))


def decide(view: SweepView, p: SweepParams) -> SymbolIntent | None:
    now, s, sym = view.now, view.session, p.symbol
    today = now.astimezone(MARKET_TZ).date()
    if s is None or s.session_date != today or sym in view.paused:
        return None
    start = max(datetime.combine(today, p.start_et, MARKET_TZ), s.open_at)
    if not (start <= now < s.close_at - p.no_trades_before_close):
        return None
    equity = view.account.equity
    if equity <= 0:
        return None
    orders = view.snapshot.orders
    midnight = datetime.combine(today, time(0), MARKET_TZ)
    if sum(1 for o in orders if o.submitted_at >= midnight) >= p.max_orders_per_day:
        return None
    if sum(1 for o in orders if o.is_open) >= p.max_open_orders:
        return None
    mine = [o for o in orders if o.symbol == sym]
    if any(o.is_open for o in mine) or any(now - o.submitted_at < p.spacing for o in mine):
        return None
    q = _usable(view.quotes.get(sym), sym, now, p)
    if q is None:
        return None
    held = max(view.snapshot.position_quantity(sym), Decimal(0))
    value = held * q.midpoint
    want = target(view, p, value)
    if want is None:
        return None

    if value - want >= p.min_trade:
        qty = min(held, ((value - want) / q.bid).to_integral_value(rounding=ROUND_UP))
        limit = q.bid.quantize(CENT, rounding=ROUND_UP)
        if qty < 1 or limit > q.ask:
            return None
        why = f"sweep: sell {sym} to free cash ({value - want:.0f} over target)"
        return SymbolIntent(sym, Intent(Side.SELL, qty, limit, why), proposed_by=CASH_SWEEP)

    if want - value >= p.min_trade:
        buys_today = sum(1 for o in mine if o.side is Side.BUY and o.submitted_at >= midnight)
        if buys_today >= p.max_buys_per_day:
            return None
        budget = min(equity * p.order_pct_equity, p.order_notional) * p.sizing_factor
        amount = min(want - value, budget, view.account.settled_cash)
        limit = q.ask.quantize(CENT, rounding=ROUND_DOWN)
        if limit < q.bid or amount <= 0:
            return None
        qty = (amount / limit).to_integral_value(rounding=ROUND_DOWN)
        if qty < 1:
            return None
        why = f"sweep: park spare cash in {sym} ({want - value:.0f} under target)"
        return SymbolIntent(sym, Intent(Side.BUY, qty, limit, why), proposed_by=CASH_SWEEP)
    return None
