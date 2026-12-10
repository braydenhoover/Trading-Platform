"""P5-7: the active momentum strategy is pure and pre-checks the policy's limits."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tests.fixed_limits import FIXED_LIMITS
from tests.strategy_helpers import falling, five_minute_bars, rising
from tradeplat.domain import (
    AccountSnapshot,
    BrokerSnapshot,
    IntradayBar,
    MarketSession,
    OrderActivity,
    Position,
    Quote,
    Side,
)
from tradeplat.execution.strategy_runner import momentum_params
from tradeplat.risk.limits import PAPER_LIMITS, RiskLimits
from tradeplat.strategy.momentum import MomentumParams, MomentumView, decide, signal
from tradeplat.strategy.universe import MOMENTUM_WATCHLIST

D = Decimal
OPEN = datetime(2026, 12, 9, 14, 30, tzinfo=UTC)  # 09:30 ET
CLOSE = datetime(2026, 12, 9, 21, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)  # 11:00 ET: 18 completed bars
SESSION = MarketSession(session_date=NOW.date(), open_at=OPEN, close_at=CLOSE, fetched_at=NOW)
P = momentum_params(FIXED_LIMITS)


def q(symbol: str, mid: str, at: datetime = NOW, spread: str = "0.02") -> Quote:
    m, h = D(mid), D(spread) / 2
    return Quote(symbol=symbol, bid=m - h, ask=m + h, previous_close=m, as_of=at)


def bars(symbol: str, closes: list[str]) -> tuple[IntradayBar, ...]:
    return tuple(five_minute_bars(symbol, OPEN, closes))


def view(
    *,
    now: datetime = NOW,
    up: tuple[str, ...] = ("AAPL",),
    down: tuple[str, ...] = (),
    held: dict[str, str] | None = None,
    orders: tuple[OrderActivity, ...] = (),
    quotes: dict[str, Quote] | None = None,
    equity: str = "100000",
    long_value: str = "0",
    paused: frozenset[str] = frozenset(),
) -> MomentumView:
    all_bars: dict[str, tuple[IntradayBar, ...]] = {}
    for s in up:
        all_bars[s] = bars(s, rising())
    for s in down:
        all_bars[s] = bars(s, falling())
    last = {s: b[-1].close for s, b in all_bars.items()}
    return MomentumView(
        now=now,
        session=SESSION,
        account=AccountSnapshot(
            equity=D(equity), settled_cash=D(equity), long_market_value=D(long_value), as_of=now
        ),
        snapshot=BrokerSnapshot(
            positions=tuple(
                Position(symbol=s, quantity=D(n), average_entry_price=D(100), as_of=now)
                for s, n in (held or {}).items()
            ),
            orders=orders,
            as_of=now,
        ),
        quotes=quotes if quotes is not None else {s: q(s, str(v), at=now) for s, v in last.items()},
        bars=all_bars,
        paused=paused,
    )


def order(
    symbol: str, side: Side, *, is_open: bool = False, at: datetime = NOW - timedelta(hours=1)
) -> OrderActivity:
    return OrderActivity(
        client_order_id=f"{symbol}-{side.value}-{at.timestamp()}-{is_open}",
        symbol=symbol,
        side=side,
        quantity=D(5),
        filled_quantity=D(0) if is_open else D(5),
        limit_price=D(100),
        submitted_at=at,
        is_open=is_open,
    )


@pytest.mark.parametrize("limits", [FIXED_LIMITS, PAPER_LIMITS])
def test_params_follow_the_risk_limits(limits: RiskLimits) -> None:
    p = momentum_params(limits)
    assert p.symbols == tuple(sorted(MOMENTUM_WATCHLIST))
    assert p.order_notional == limits.max_order_notional
    assert p.order_pct_equity == limits.max_order_pct_equity
    assert p.sizing_factor < 1
    assert p.max_orders_per_day < limits.max_orders_per_day
    assert p.max_open_orders == limits.max_open_orders
    assert p.max_positions == limits.max_open_positions
    assert p.max_gross_pct_equity == limits.max_gross_exposure_pct_equity
    assert p.max_buys_per_symbol_per_day <= limits.max_orders_per_symbol_per_day


def test_buys_a_rising_symbol_at_the_ask_inside_the_order_cap() -> None:
    chosen = decide(view(), P)
    assert chosen is not None
    assert chosen.symbol == "AAPL"
    i = chosen.intent
    assert i.side is Side.BUY
    assert i.limit_price == D("103.41")  # last close 103.40 + half spread
    assert i.quantity == 17  # 90% of min(2% of 100k, 2,000) = 1,800
    assert i.quantity * i.limit_price <= D(2000)


def test_picks_the_strongest_signal() -> None:
    v = view(up=("AAPL", "MSFT"))
    strong = bars("MSFT", rising(step="0.50"))
    v.bars["MSFT"] = strong
    v.quotes["MSFT"] = q("MSFT", str(strong[-1].close))
    chosen = decide(v, P)
    assert chosen is not None
    assert chosen.symbol == "MSFT"


def test_flat_or_falling_without_a_position_does_nothing() -> None:
    assert decide(view(up=(), down=("AAPL",)), P) is None


def test_sells_a_falling_position_at_the_bid() -> None:
    chosen = decide(view(up=(), down=("NVDA",), held={"NVDA": "7"}), P)
    assert chosen is not None
    assert (chosen.symbol, chosen.intent.side, chosen.intent.quantity) == ("NVDA", Side.SELL, D(7))
    assert chosen.intent.limit_price == D("96.59")


def test_exits_come_before_entries() -> None:
    chosen = decide(view(up=("AAPL",), down=("NVDA",), held={"NVDA": "7"}), P)
    assert chosen is not None
    assert chosen.intent.side is Side.SELL


def test_holds_a_rising_position() -> None:
    assert decide(view(up=("AAPL",), held={"AAPL": "5"}), P) is None


def test_holds_overnight_by_default() -> None:
    """D-056: no end-of-day sale; a rising position is still held at 15:59 ET."""
    assert P.flatten_before_close is None
    late = CLOSE - timedelta(minutes=1)
    assert decide(view(now=late, up=("AAPL",), held={"AAPL": "5"}), P) is None


def test_weak_position_still_exits_late_in_the_day() -> None:
    late = CLOSE - timedelta(minutes=5)
    chosen = decide(view(now=late, up=(), down=("NVDA",), held={"NVDA": "7"}), P)
    assert chosen is not None
    assert chosen.intent.side is Side.SELL


def test_optional_flatten_sells_before_the_close() -> None:
    p = replace(P, flatten_before_close=timedelta(minutes=15))
    late = CLOSE - timedelta(minutes=15)
    chosen = decide(view(now=late, up=("AAPL",), held={"AAPL": "5"}), p)
    assert chosen is not None
    assert chosen.intent.side is Side.SELL
    assert "before the close" in chosen.intent.rationale
    assert (
        decide(view(now=late - timedelta(minutes=1), up=("AAPL",), held={"AAPL": "5"}), p) is None
    )


def test_no_new_entries_in_the_last_30_minutes() -> None:
    assert decide(view(now=CLOSE - timedelta(minutes=30)), P) is None
    assert decide(view(now=CLOSE - timedelta(minutes=31)), P) is not None


def test_nothing_before_0945_or_after_the_close() -> None:
    assert decide(view(now=datetime(2026, 12, 9, 14, 44, tzinfo=UTC)), P) is None
    assert decide(view(now=CLOSE), P) is None


def test_needs_twelve_completed_bars() -> None:
    v = view()
    v.bars["AAPL"] = bars("AAPL", rising(11))
    assert decide(v, P) is None
    # A bar still forming (less than one interval old) does not count.
    early = OPEN + timedelta(minutes=5 * 11 + 3)
    assert signal(bars("AAPL", rising(12)), now=early, p=P) is None
    done = OPEN + timedelta(minutes=5 * 12)
    assert signal(bars("AAPL", rising(12)), now=done, p=P) is not None


def test_overnight_position_has_a_signal_at_the_next_open() -> None:
    """Yesterday's afternoon bars plus today's first ones give a signal by 09:45."""
    yesterday_close = CLOSE - timedelta(days=1)
    afternoon = five_minute_bars("NVDA", yesterday_close - timedelta(minutes=60), rising(12))
    # Today opens 3% lower: the gap shows up as a weak signal right away.
    morning = five_minute_bars("NVDA", OPEN, ["101.00", "100.90", "100.80"])
    at = OPEN + timedelta(minutes=15)  # 09:45 ET
    nvda = tuple(afternoon + morning)
    ratio = signal(nvda, now=at, p=P)
    assert ratio is not None
    assert ratio < 1 - P.band
    v = view(now=at, up=(), held={"NVDA": "7"})
    v.bars["NVDA"] = nvda
    v.quotes["NVDA"] = q("NVDA", "100.80", at=at)
    chosen = decide(v, P)
    assert chosen is not None
    assert (chosen.symbol, chosen.intent.side) == ("NVDA", Side.SELL)


def test_extended_hours_and_old_bars_are_ignored() -> None:
    pre_market = tuple(five_minute_bars("AAPL", OPEN - timedelta(hours=3), rising(30)))
    assert signal(pre_market, now=OPEN + timedelta(minutes=1), p=P) is None  # 06:30-09:00 ET
    old = tuple(five_minute_bars("AAPL", OPEN - timedelta(days=6), rising()))
    assert signal(old, now=NOW, p=P) is None


def test_band_edge() -> None:
    p = MomentumParams(**{**{f: getattr(P, f) for f in P.__slots__}, "band": D("0.5")})
    assert decide(view(), p) is None


def test_open_order_or_pause_blocks_that_symbol_only() -> None:
    v = view(up=("AAPL", "MSFT"), orders=(order("AAPL", Side.BUY, is_open=True),))
    chosen = decide(v, P)
    assert chosen is not None
    assert chosen.symbol == "MSFT"
    chosen = decide(view(up=("AAPL", "MSFT"), paused=frozenset({"AAPL"})), P)
    assert chosen is not None
    assert chosen.symbol == "MSFT"


def test_two_buys_per_symbol_per_day() -> None:
    two = (order("AAPL", Side.BUY), order("AAPL", Side.BUY, at=NOW - timedelta(hours=2)))
    assert decide(view(orders=two), P) is None
    yesterday = tuple(order("AAPL", Side.BUY, at=NOW - timedelta(days=1)) for _ in range(1))
    assert decide(view(orders=yesterday), P) is not None


def test_no_reentry_within_30_minutes_of_selling() -> None:
    recent = (order("AAPL", Side.SELL, at=NOW - timedelta(minutes=29)),)
    assert decide(view(orders=recent), P) is None
    older = (order("AAPL", Side.SELL, at=NOW - timedelta(minutes=31)),)
    assert decide(view(orders=older), P) is not None


def test_stale_or_wide_quote_skips_that_symbol() -> None:
    v = view(up=("AAPL",))
    v.quotes["AAPL"] = q("AAPL", "103.40", at=NOW - timedelta(seconds=6))
    assert decide(v, P) is None
    v.quotes["AAPL"] = q("AAPL", "103.40", spread="0.30")
    assert decide(v, P) is None
    v.quotes.pop("AAPL")
    assert decide(v, P) is None


@pytest.mark.parametrize(
    "kwargs",
    [
        # 16 orders today already (20 minus 4 kept in reserve).
        {
            "orders": tuple(
                order("MSFT", Side.BUY, at=NOW - timedelta(minutes=10 + i)) for i in range(16)
            )
        },
        # 5 open orders on other symbols.
        {
            "orders": tuple(
                order(s, Side.BUY, is_open=True) for s in ("MSFT", "NVDA", "META", "QQQ", "SPY")
            )
        },
        # 8 positions held.
        {"held": {s: "1" for s in ("MSFT", "NVDA", "META", "QQQ", "SPY", "IWM", "DIA", "AMZN")}},
        # Gross exposure would pass 50% of equity.
        {"long_value": "48500"},
    ],
)
def test_portfolio_limits_are_prechecked(kwargs: dict[str, object]) -> None:
    v = view(**kwargs)  # type: ignore[arg-type]
    for s in v.snapshot.positions:
        v.bars.setdefault(s.symbol, bars(s.symbol, rising()))
        v.quotes.setdefault(s.symbol, q(s.symbol, "103.40"))
    assert decide(v, P) is None


def test_no_session() -> None:
    v = view()
    v2 = MomentumView(**{**{f: getattr(v, f) for f in v.__slots__}, "session": None})
    assert decide(v2, P) is None


def test_small_account_cannot_afford_a_share() -> None:
    assert decide(view(equity="5000"), P) is None  # 90% of 100 = 90 < one share


def test_watchlist_leaves_out_core_and_cash_sweep_funds() -> None:
    # Core ETFs belong to core_hold; SGOV is a cash-parking fund, not a trade (D-058).
    assert not {"SPY", "QQQ", "DIA", "IWM", "SGOV"} & set(MOMENTUM_WATCHLIST)
    assert len(MOMENTUM_WATCHLIST) == len(set(MOMENTUM_WATCHLIST)) == 30
