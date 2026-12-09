"""P5-1: the SPY trend starter strategy is a pure, conservative decider."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tests.harness import NOW, TODAY
from tests.strategy_helpers import weekday_bars
from tradeplat.domain import (
    AccountSnapshot,
    BrokerSnapshot,
    DailyBar,
    MarketSession,
    OrderActivity,
    Position,
    Quote,
    Side,
)
from tradeplat.risk.limits import PAPER_LIMITS
from tradeplat.strategy import Intent, MarketView, TrendParams, decide
from tradeplat.strategy.spy_trend import sma

D = Decimal
SESSION = MarketSession(
    session_date=TODAY,
    open_at=datetime(2026, 12, 9, 14, 30, tzinfo=UTC),
    close_at=datetime(2026, 12, 9, 21, 0, tzinfo=UTC),
    fetched_at=NOW,
)
BARS = tuple(weekday_bars("SPY", TODAY, 25))  # average 600.00


def quote(bid: str, ask: str, at: datetime = NOW) -> Quote:
    return Quote(symbol="SPY", bid=D(bid), ask=D(ask), previous_close=D("600"), as_of=at)


ABOVE = quote("604.00", "604.10")  # mid 604.05, +0.675%
BELOW = quote("596.90", "597.00")  # mid 596.95, -0.508%
INSIDE = quote("601.00", "601.10")  # inside the band


def view(
    q: Quote = ABOVE,
    *,
    now: datetime = NOW,
    held: str = "0",
    orders: tuple[OrderActivity, ...] = (),
    bars: tuple[DailyBar, ...] = BARS,
    session: MarketSession | None = SESSION,
    equity: str = "100000",
) -> MarketView:
    positions = (
        ()
        if D(held) == 0
        else (Position(symbol="SPY", quantity=D(held), average_entry_price=D(600), as_of=now),)
    )
    return MarketView(
        now=now,
        session=session,
        quote=q,
        bars=bars,
        account=AccountSnapshot(
            equity=D(equity), settled_cash=D(equity), long_market_value=D(0), as_of=now
        ),
        snapshot=BrokerSnapshot(positions=positions, orders=orders, as_of=now),
    )


def order(side: Side, *, is_open: bool, at: datetime = NOW, symbol: str = "SPY") -> OrderActivity:
    return OrderActivity(
        client_order_id=f"{side.value}-{at.timestamp()}-{is_open}",
        symbol=symbol,
        side=side,
        quantity=D(2),
        filled_quantity=D(0) if is_open else D(2),
        limit_price=D("600"),
        submitted_at=at,
        is_open=is_open,
    )


def test_buys_above_the_band_at_the_ask_within_its_budget() -> None:
    intent = decide(view())
    assert intent == Intent(Side.BUY, D(2), D("604.10"), intent.rationale if intent else "")
    assert intent is not None
    assert "entry" in intent.rationale
    assert intent.quantity * intent.limit_price <= D(1500)


def test_budget_is_well_inside_the_risk_policy_order_cap() -> None:
    p = TrendParams()
    assert p.target_notional < PAPER_LIMITS.max_order_notional
    assert p.target_pct_equity < PAPER_LIMITS.max_order_pct_equity
    assert p.symbol in PAPER_LIMITS.allowlist
    assert p.max_quote_age <= PAPER_LIMITS.max_quote_age


def test_small_account_sizes_by_percent_of_equity() -> None:
    # 1.5% of 50,000 = 750 -> 1 share at 604.10
    intent = decide(view(equity="50000"))
    assert intent is not None
    assert intent.quantity == 1


def test_too_small_to_buy_one_share_does_nothing() -> None:
    assert decide(view(equity="30000")) is None  # 450 < one share


def test_sells_whole_position_below_the_band_at_the_bid() -> None:
    intent = decide(view(BELOW, held="3"))
    assert intent is not None
    assert (intent.side, intent.quantity, intent.limit_price) == (Side.SELL, D(3), D("596.90"))
    assert "exit" in intent.rationale


@pytest.mark.parametrize(
    ("q", "held"),
    [(INSIDE, "0"), (INSIDE, "2"), (ABOVE, "2"), (BELOW, "0")],
)
def test_holds_otherwise(q: Quote, held: str) -> None:
    assert decide(view(q, held=held)) is None


def test_band_edges() -> None:
    # +0.5% exactly buys, -0.5% exactly sells.
    assert decide(view(quote("602.95", "603.05"))) is not None
    assert decide(view(quote("596.95", "597.05"), held="1")) is not None
    assert decide(view(quote("602.94", "603.04"))) is None


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 12, 9, 14, 44, 59, tzinfo=UTC),  # 09:44:59 ET
        datetime(2026, 12, 9, 20, 30, tzinfo=UTC),  # 15:30 ET, 30 min before close
        datetime(2026, 12, 9, 22, 0, tzinfo=UTC),  # after the close
    ],
)
def test_outside_its_window(now: datetime) -> None:
    assert decide(view(quote("604.00", "604.10", at=now), now=now)) is None


def test_inside_its_window_edges() -> None:
    now = datetime(2026, 12, 9, 14, 45, tzinfo=UTC)  # 09:45 ET
    assert decide(view(quote("604.00", "604.10", at=now), now=now)) is not None


def test_early_close_day_stops_30_minutes_before_the_close() -> None:
    early = SESSION.model_copy(update={"close_at": datetime(2026, 12, 9, 18, 0, tzinfo=UTC)})
    at = datetime(2026, 12, 9, 17, 31, tzinfo=UTC)  # 12:31 ET
    assert decide(view(quote("604.00", "604.10", at=at), now=at, session=early)) is None


def test_no_session_or_wrong_day() -> None:
    assert decide(view(session=None)) is None
    other = SESSION.model_copy(update={"session_date": TODAY - timedelta(days=1)})
    assert decide(view(session=other)) is None


def test_never_while_an_order_is_open() -> None:
    assert decide(view(orders=(order(Side.SELL, is_open=True),))) is None
    assert decide(view(BELOW, held="2", orders=(order(Side.BUY, is_open=True),))) is None


def test_other_symbols_orders_do_not_block() -> None:
    assert decide(view(orders=(order(Side.BUY, is_open=True, symbol="AAPL"),))) is not None


def test_one_buy_and_one_sell_per_day() -> None:
    done_buy = order(Side.BUY, is_open=False, at=NOW - timedelta(minutes=30))
    assert decide(view(orders=(done_buy,))) is None
    done_sell = order(Side.SELL, is_open=False, at=NOW - timedelta(minutes=30))
    assert decide(view(BELOW, held="2", orders=(done_sell,))) is None
    # Yesterday's orders do not count.
    yesterday = order(Side.BUY, is_open=False, at=NOW - timedelta(days=1))
    assert decide(view(orders=(yesterday,))) is not None


def test_stale_or_future_quote() -> None:
    assert decide(view(quote("604.00", "604.10", at=NOW - timedelta(seconds=6)))) is None
    assert decide(view(quote("604.00", "604.10", at=NOW + timedelta(seconds=1)))) is None


def test_wide_spread() -> None:
    assert decide(view(quote("603.00", "605.00"))) is None  # 0.33%


def test_wrong_symbol_quote() -> None:
    q = Quote(symbol="QQQ", bid=D("604"), ask=D("604.1"), previous_close=D(600), as_of=NOW)
    assert decide(view(q)) is None


def test_needs_twenty_recent_bars_and_ignores_today() -> None:
    assert decide(view(bars=BARS[-19:])) is None
    stale = tuple(weekday_bars("SPY", TODAY - timedelta(days=10), 25))
    assert decide(view(bars=stale)) is None
    today_bar = DailyBar(symbol="SPY", session_date=TODAY, close=D("10000"))
    assert decide(view(bars=(*BARS, today_bar))) is not None  # today's bar is ignored


def test_average_uses_the_last_twenty_closes() -> None:
    old = tuple(b.model_copy(update={"close": D(1)}) for b in BARS[:5])
    assert sma(old + BARS[5:], 20) == D(600)
    assert sma(BARS[:5] + BARS[5:-1] + (BARS[-1].model_copy(update={"close": D(620)}),), 20) == D(
        601
    )


def test_never_shorts_or_adds() -> None:
    assert decide(view(held="-1")) is None
    assert decide(view(BELOW, held="-1")) is None
    assert decide(view(ABOVE, held="1")) is None


def test_sub_penny_prices_are_rounded_toward_the_market() -> None:
    buy = decide(view(quote("604.001", "604.109")))
    assert buy is not None
    assert buy.limit_price == D("604.10")
    sell = decide(view(quote("596.901", "596.999"), held="1"))
    assert sell is not None
    assert sell.limit_price == D("596.91")
