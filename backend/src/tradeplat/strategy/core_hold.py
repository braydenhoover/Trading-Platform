"""Long-term "core" holdings: about half the account in index funds (D-055).

Buy and hold. For each core symbol the target is ``weight x equity`` (capped by the
policy's per-position notional). Each call proposes at most one buy, for the core
symbol furthest below its target, sized to at most 90% of the per-order cap. It
never sells: the core is meant to be held for months. The intraday momentum
strategy is told to leave these symbols alone, so it never sells them either.

Guard rails, all pre-checks (the risk engine still checks everything):

* only from 09:45 ET until 30 minutes before the close;
* nothing for a symbol with an open order, a buy in the last ``spacing`` (keeps
  clear of the engine's duplicate-order window), a stale quote or a wide spread;
* no top-up unless the holding is more than ``tolerance`` below target, so normal
  price wiggles do not cause trades;
* the policy's orders-per-day, open-orders and gross-exposure caps.

Pure: Decimal only, no clock, network or database.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import ROUND_DOWN, Decimal

from tradeplat.domain.market import AccountSnapshot, BrokerSnapshot, MarketSession, Quote
from tradeplat.domain.types import Side
from tradeplat.strategy.momentum import MARKET_TZ, SymbolIntent
from tradeplat.strategy.spy_trend import Intent

CORE_HOLD = "strategy:core_hold"
CENT = Decimal("0.01")

# Half the account, spread over four index funds (none near the 20% per-stock cap).
CORE_WEIGHTS: tuple[tuple[str, Decimal], ...] = (
    ("SPY", Decimal("0.18")),  # 500 largest US companies
    ("QQQ", Decimal("0.14")),  # 100 largest Nasdaq companies (tech-heavy)
    ("DIA", Decimal("0.09")),  # 30 large "blue chip" companies
    ("IWM", Decimal("0.09")),  # 2,000 smaller US companies
)


@dataclass(frozen=True, slots=True)
class CoreParams:
    weights: tuple[tuple[str, Decimal], ...]
    # Sizing and portfolio caps: the runner fills these from the risk limits.
    order_pct_equity: Decimal
    order_notional: Decimal
    position_notional: Decimal
    max_orders_per_day: int
    max_open_orders: int
    max_gross_pct_equity: Decimal
    max_spread: Decimal = Decimal("0.002")
    max_quote_age: timedelta = timedelta(seconds=5)
    sizing_factor: Decimal = Decimal("0.9")
    tolerance: Decimal = Decimal("0.05")
    spacing: timedelta = timedelta(minutes=2)
    start_et: time = time(9, 45)
    no_entries_before_close: timedelta = timedelta(minutes=30)

    @property
    def symbols(self) -> frozenset[str]:
        return frozenset(s for s, _ in self.weights)


@dataclass(frozen=True, slots=True)
class CoreView:
    now: datetime
    session: MarketSession | None
    account: AccountSnapshot
    snapshot: BrokerSnapshot
    quotes: dict[str, Quote]
    paused: frozenset[str] = frozenset()


def _usable_quote(q: Quote | None, symbol: str, now: datetime, p: CoreParams) -> Quote | None:
    if q is None or q.symbol != symbol:
        return None
    if not (timedelta(0) <= now - q.as_of <= p.max_quote_age):
        return None
    if (q.ask - q.bid) / q.midpoint > p.max_spread:
        return None
    return q


def shortfall(view: CoreView, p: CoreParams) -> Decimal | None:
    """Dollars the core still has to buy to reach its targets; None if a quote is unusable."""
    total = Decimal(0)
    for sym, weight in p.weights:
        q = _usable_quote(view.quotes.get(sym), sym, view.now, p)
        if q is None:
            return None
        target = min(view.account.equity * weight, p.position_notional)
        value = max(view.snapshot.position_quantity(sym), Decimal(0)) * q.midpoint
        total += max(Decimal(0), target - value)
    return total


def decide(view: CoreView, p: CoreParams) -> SymbolIntent | None:
    now, s = view.now, view.session
    today = now.astimezone(MARKET_TZ).date()
    if s is None or s.session_date != today:
        return None
    start = max(datetime.combine(today, p.start_et, MARKET_TZ), s.open_at)
    if not (start <= now < s.close_at - p.no_entries_before_close):
        return None
    equity = view.account.equity
    if equity <= 0:
        return None
    midnight = datetime.combine(today, time(0), MARKET_TZ)
    orders = view.snapshot.orders
    if sum(1 for o in orders if o.submitted_at >= midnight) >= p.max_orders_per_day:
        return None
    if sum(1 for o in orders if o.is_open) >= p.max_open_orders:
        return None
    open_buys = sum(
        (o.remaining_quantity * o.limit_price for o in orders if o.is_open and o.side is Side.BUY),
        Decimal(0),
    )
    gross_room = equity * p.max_gross_pct_equity - view.account.long_market_value - open_buys
    budget = min(equity * p.order_pct_equity, p.order_notional) * p.sizing_factor

    best: tuple[Decimal, str, Quote, Decimal] | None = None
    for sym, weight in p.weights:
        if sym in view.paused:
            continue
        if any(o.symbol == sym and o.is_open for o in orders):
            continue
        if any(
            o.symbol == sym and o.side is Side.BUY and now - o.submitted_at < p.spacing
            for o in orders
        ):
            continue
        q = _usable_quote(view.quotes.get(sym), sym, now, p)
        if q is None:
            continue
        target = min(equity * weight, p.position_notional)
        value = max(view.snapshot.position_quantity(sym), Decimal(0)) * q.midpoint
        if value >= target * (1 - p.tolerance):
            continue
        shortfall = (target - value) / target
        if best is None or shortfall > best[0]:
            best = (shortfall, sym, q, target - value)
    if best is None:
        return None
    _, sym, q, gap = best
    amount = min(gap, budget, gross_room)
    limit = q.ask.quantize(CENT, rounding=ROUND_DOWN)
    if limit < q.bid or amount <= 0:
        return None
    qty = (amount / limit).to_integral_value(rounding=ROUND_DOWN)
    if qty < 1:
        return None
    return SymbolIntent(
        sym,
        Intent(Side.BUY, qty, limit, f"core {sym}: {gap:.0f} below long-term target"),
        proposed_by=CORE_HOLD,
    )
