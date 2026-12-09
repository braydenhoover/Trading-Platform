"""Starter strategy for the Phase 5 paper run: SPY above or below its 20-day average.

Rules, checked in this order (any "no" means do nothing this minute):
1. Only inside its own window: 09:45 ET until 30 minutes before today's close.
   That sits inside the risk policy's 09:35-15:55 window, with room to spare.
2. Never while any order for the symbol is still open.
3. Inputs must be complete: a quote no older than 5 s with a spread of at most
   0.20%, and at least 20 completed daily closes, the latest within 7 days.
4. Exit: holding shares and the price is 0.5% or more below the average -> sell
   the whole position at the bid. At most one strategy sell per day.
5. Entry: no shares and the price is 0.5% or more above the average -> buy at the
   ask, sized to the smaller of 1.5% of equity and $1,500 (the policy allows 2%
   and $2,000 per order). At most one strategy buy per day; never add to a position.

The 0.5% band on each side keeps it from flipping in and out around the line.
Everything here is Decimal; nothing reads the clock, the network or the database.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from zoneinfo import ZoneInfo

from tradeplat.domain.market import (
    AccountSnapshot,
    BrokerSnapshot,
    DailyBar,
    MarketSession,
    Quote,
)
from tradeplat.domain.types import Side

MARKET_TZ = ZoneInfo("America/New_York")
CENT = Decimal("0.01")

SPY_TREND = "strategy:spy_trend"


@dataclass(frozen=True, slots=True)
class TrendParams:
    symbol: str = "SPY"
    sma_days: int = 20
    band: Decimal = Decimal("0.005")
    max_spread: Decimal = Decimal("0.002")
    target_pct_equity: Decimal = Decimal("0.015")
    target_notional: Decimal = Decimal("1500")
    start_et: time = time(9, 45)
    stop_before_close: timedelta = timedelta(minutes=30)
    max_quote_age: timedelta = timedelta(seconds=5)
    max_bar_age: timedelta = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class MarketView:
    """Everything the strategy may look at, read just before it decides."""

    now: datetime
    session: MarketSession | None
    quote: Quote
    bars: tuple[DailyBar, ...]
    account: AccountSnapshot
    snapshot: BrokerSnapshot


@dataclass(frozen=True, slots=True)
class Intent:
    side: Side
    quantity: Decimal
    limit_price: Decimal
    rationale: str


def sma(bars: tuple[DailyBar, ...], days: int) -> Decimal:
    closes = [b.close for b in bars[-days:]]
    return sum(closes, Decimal(0)) / Decimal(len(closes))


def decide(view: MarketView, p: TrendParams = TrendParams()) -> Intent | None:
    now, q = view.now, view.quote
    today = now.astimezone(MARKET_TZ).date()

    # 1. Window.
    s = view.session
    if s is None or s.session_date != today:
        return None
    start = max(datetime.combine(today, p.start_et, MARKET_TZ), s.open_at)
    if not (start <= now < s.close_at - p.stop_before_close):
        return None

    # 2. Nothing in flight for this symbol.
    mine = [o for o in view.snapshot.orders if o.symbol == p.symbol]
    if any(o.is_open for o in mine):
        return None

    # 3. Complete, fresh inputs.
    if q.symbol != p.symbol or not (timedelta(0) <= now - q.as_of <= p.max_quote_age):
        return None
    mid = q.midpoint
    if (q.ask - q.bid) / mid > p.max_spread:
        return None
    past = tuple(b for b in view.bars if b.symbol == p.symbol and b.session_date < today)
    if len(past) < p.sma_days:
        return None
    if today - past[-1].session_date > p.max_bar_age:
        return None
    avg = sma(past, p.sma_days)
    held = view.snapshot.position_quantity(p.symbol)
    if held < 0:
        return None  # long only; a short is reconciliation's problem, not ours
    since_midnight = datetime.combine(today, time(0), MARKET_TZ)
    traded_today = {o.side for o in mine if o.submitted_at >= since_midnight}
    why = f"{p.symbol} mid {mid:.2f} vs {p.sma_days}-day average {avg:.2f}"

    # 4. Exit.
    if held > 0:
        if mid <= avg * (1 - p.band) and Side.SELL not in traded_today:
            limit = q.bid.quantize(CENT, rounding=ROUND_UP)
            return Intent(Side.SELL, held, limit, f"exit: {why}")
        return None

    # 5. Entry.
    if mid >= avg * (1 + p.band) and Side.BUY not in traded_today:
        limit = q.ask.quantize(CENT, rounding=ROUND_DOWN)
        if limit < q.bid:
            return None
        budget = min(view.account.equity * p.target_pct_equity, p.target_notional)
        qty = (budget / limit).to_integral_value(rounding=ROUND_DOWN)
        if qty < 1:
            return None
        return Intent(Side.BUY, qty, limit, f"entry: {why}")
    return None
