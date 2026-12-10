"""Active intraday momentum across a watchlist (D-053, D-058).

Each minute, for every symbol, compare the average of the last 3 completed
5-minute closes ("fast", 15 minutes) with the last 12 ("slow", one hour). Bars
come from regular trading hours over the last few sessions, so a position held
overnight has a signal from the first minutes of the next day, and an overnight
gap shows up in it. At most one order per minute, exits first:

1. Exit: holding shares and fast is 0.10% or more below slow -> sell all at the bid.
   Positions are held overnight (D-056): there is no end-of-day sale unless
   ``flatten_before_close`` is set. The long-term core holdings in ``leave_alone``
   (D-055) are never touched here.
2. Entry: no shares, fast 0.10% or more above slow -> buy at the ask, sized to 90%
   of the risk policy's per-order cap. Strongest signal first. Not in the last
   30 minutes of the session, at most 2 buys per symbol per day, and not within
   30 minutes of selling that symbol.
3. Nothing for a symbol with an open order, a quote older than 5 s, a spread
   over 0.20%, or fewer than 12 completed bars in the lookback.
4. The policy's portfolio limits (orders per day, open orders, open positions,
   gross exposure) are pre-checked so the strategy does not propose what the
   risk engine would reject. The engine still checks everything.

Pure: Decimal only, no clock, network or database.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from zoneinfo import ZoneInfo

from tradeplat.domain.market import (
    AccountSnapshot,
    BrokerSnapshot,
    IntradayBar,
    MarketSession,
    Quote,
)
from tradeplat.domain.types import Side
from tradeplat.strategy.spy_trend import Intent

MARKET_TZ = ZoneInfo("America/New_York")
CENT = Decimal("0.01")

MOMENTUM = "strategy:momentum"


@dataclass(frozen=True, slots=True)
class MomentumParams:
    symbols: tuple[str, ...]
    # Sizing and portfolio caps: the runner fills these from the risk limits.
    order_pct_equity: Decimal
    order_notional: Decimal
    max_orders_per_day: int
    max_open_orders: int
    max_positions: int
    max_gross_pct_equity: Decimal
    # Signal
    bar_minutes: int = 5
    fast_bars: int = 3
    slow_bars: int = 12
    band: Decimal = Decimal("0.001")
    max_spread: Decimal = Decimal("0.002")
    max_quote_age: timedelta = timedelta(seconds=5)
    sizing_factor: Decimal = Decimal("0.9")
    # Pacing
    start_et: time = time(9, 45)
    no_entries_before_close: timedelta = timedelta(minutes=30)
    # None: hold overnight (D-056). A value sells every momentum position from that
    # long before the close.
    flatten_before_close: timedelta | None = None
    # How far back bars are used: enough to span a long weekend.
    bar_lookback: timedelta = timedelta(days=5)
    max_buys_per_symbol_per_day: int = 2
    reentry_cooldown: timedelta = timedelta(minutes=30)
    # Long-term holdings owned by another strategy (core_hold): never sold or bought here.
    leave_alone: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class MomentumView:
    now: datetime
    session: MarketSession | None
    account: AccountSnapshot
    snapshot: BrokerSnapshot
    quotes: dict[str, Quote]
    bars: dict[str, tuple[IntradayBar, ...]]
    # Symbols the runner is holding back (recently rejected by the risk engine).
    paused: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class SymbolIntent:
    symbol: str
    intent: Intent
    # Which strategy proposed it, for the audit trail; None means the runner's own.
    proposed_by: str | None = None


def _avg(values: list[Decimal]) -> Decimal:
    return sum(values, Decimal(0)) / Decimal(len(values))


def _usable_quote(q: Quote | None, symbol: str, now: datetime, p: MomentumParams) -> Quote | None:
    if q is None or q.symbol != symbol:
        return None
    if not (timedelta(0) <= now - q.as_of <= p.max_quote_age):
        return None
    if (q.ask - q.bid) / q.midpoint > p.max_spread:
        return None
    return q


REGULAR_OPEN, REGULAR_CLOSE = time(9, 30), time(16, 0)


def _regular_hours(b: IntradayBar) -> bool:
    t = b.stamped_at.astimezone(MARKET_TZ).time()
    return REGULAR_OPEN <= t < REGULAR_CLOSE


def signal(bars: tuple[IntradayBar, ...], *, now: datetime, p: MomentumParams) -> Decimal | None:
    """fast / slow, from completed regular-hours bars in the lookback; None if too few.

    A bar counts as complete only a full interval after its stamp (D-053).
    """
    interval = timedelta(minutes=p.bar_minutes)
    done = sorted(
        (
            b
            for b in bars
            if now - p.bar_lookback <= b.stamped_at
            and b.stamped_at + interval <= now
            and _regular_hours(b)
        ),
        key=lambda b: b.stamped_at,
    )
    if len(done) < p.slow_bars:
        return None
    closes = [b.close for b in done]
    return _avg(closes[-p.fast_bars :]) / _avg(closes[-p.slow_bars :])


def decide(view: MomentumView, p: MomentumParams) -> SymbolIntent | None:
    now, s = view.now, view.session
    today = now.astimezone(MARKET_TZ).date()
    if s is None or s.session_date != today:
        return None
    start = max(datetime.combine(today, p.start_et, MARKET_TZ), s.open_at)
    if not (start <= now < s.close_at):
        return None
    midnight = datetime.combine(today, time(0), MARKET_TZ)
    orders = view.snapshot.orders
    today_orders = [o for o in orders if o.submitted_at >= midnight]
    open_symbols = {o.symbol for o in orders if o.is_open}
    flatten = p.flatten_before_close is not None and now >= s.close_at - p.flatten_before_close

    # 1. Exits, in symbol order.
    for sym in sorted({pos.symbol for pos in view.snapshot.positions}):
        held = view.snapshot.position_quantity(sym)
        if held <= 0 or sym in open_symbols or sym in view.paused or sym in p.leave_alone:
            continue
        q = _usable_quote(view.quotes.get(sym), sym, now, p)
        if q is None:
            continue
        ratio = signal(view.bars.get(sym, ()), now=now, p=p)
        weak = ratio is not None and ratio <= 1 - p.band
        if flatten or weak:
            why = "flat before the close" if flatten else f"fast/slow {ratio:.4f}"
            limit = q.bid.quantize(CENT, rounding=ROUND_UP)
            return SymbolIntent(sym, Intent(Side.SELL, held, limit, f"exit {sym}: {why}"))

    # 2. Entries.
    if now >= s.close_at - p.no_entries_before_close:
        return None
    if len(today_orders) >= p.max_orders_per_day:
        return None
    if sum(1 for o in orders if o.is_open) >= p.max_open_orders:
        return None
    held_symbols = {pos.symbol for pos in view.snapshot.positions if pos.quantity > 0}
    if len(held_symbols | open_symbols) >= p.max_positions:
        return None
    equity = view.account.equity
    if equity <= 0:
        return None
    budget = min(equity * p.order_pct_equity, p.order_notional) * p.sizing_factor
    open_buys = sum(
        (o.remaining_quantity * o.limit_price for o in orders if o.is_open and o.side is Side.BUY),
        Decimal(0),
    )
    if view.account.long_market_value + open_buys + budget > equity * p.max_gross_pct_equity:
        return None

    best: tuple[Decimal, str, Quote] | None = None
    for sym in p.symbols:
        if sym in p.leave_alone:
            continue
        if sym in held_symbols or sym in open_symbols or sym in view.paused:
            continue
        mine = [o for o in today_orders if o.symbol == sym]
        if sum(1 for o in mine if o.side is Side.BUY) >= p.max_buys_per_symbol_per_day:
            continue
        if any(o.side is Side.SELL and now - o.submitted_at < p.reentry_cooldown for o in mine):
            continue
        q = _usable_quote(view.quotes.get(sym), sym, now, p)
        if q is None:
            continue
        ratio = signal(view.bars.get(sym, ()), now=now, p=p)
        if ratio is None or ratio < 1 + p.band:
            continue
        if best is None or ratio > best[0]:
            best = (ratio, sym, q)
    if best is None:
        return None
    ratio, sym, q = best
    limit = q.ask.quantize(CENT, rounding=ROUND_DOWN)
    if limit < q.bid:
        return None
    qty = (budget / limit).to_integral_value(rounding=ROUND_DOWN)
    if qty < 1:
        return None
    return SymbolIntent(sym, Intent(Side.BUY, qty, limit, f"entry {sym}: fast/slow {ratio:.4f}"))
