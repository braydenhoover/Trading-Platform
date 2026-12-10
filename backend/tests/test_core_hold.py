"""D-055: the long-term core sleeve is pure, buys only, and stays inside the policy."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tests.fixed_limits import FIXED_LIMITS
from tests.strategy_helpers import falling, five_minute_bars
from tradeplat.domain import (
    AccountSnapshot,
    BrokerSnapshot,
    MarketSession,
    OrderActivity,
    Position,
    Quote,
    Side,
)
from tradeplat.execution.strategy_runner import core_params, momentum_params
from tradeplat.risk.limits import PAPER_LIMITS
from tradeplat.strategy import momentum
from tradeplat.strategy.core_hold import CORE_HOLD, CORE_WEIGHTS, CoreView, decide
from tradeplat.strategy.momentum import MomentumView

D = Decimal
OPEN = datetime(2026, 12, 9, 14, 30, tzinfo=UTC)
CLOSE = datetime(2026, 12, 9, 21, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)  # 11:00 ET
SESSION = MarketSession(session_date=NOW.date(), open_at=OPEN, close_at=CLOSE, fetched_at=NOW)
C = core_params(PAPER_LIMITS)
PRICES = {"SPY": "600", "QQQ": "500", "DIA": "450", "IWM": "230"}


def q(symbol: str, mid: str, at: datetime = NOW) -> Quote:
    m = D(mid)
    return Quote(symbol=symbol, bid=m - D("0.01"), ask=m + D("0.01"), previous_close=m, as_of=at)


def view(
    *,
    now: datetime = NOW,
    held: dict[str, str] | None = None,
    orders: tuple[OrderActivity, ...] = (),
    equity: str = "100000",
    long_value: str | None = None,
) -> CoreView:
    held = held or {}
    lv = long_value or str(sum((D(n) * D(PRICES[s]) for s, n in held.items()), D(0)))
    return CoreView(
        now=now,
        session=SESSION,
        account=AccountSnapshot(
            equity=D(equity), settled_cash=D(equity), long_market_value=D(lv), as_of=now
        ),
        snapshot=BrokerSnapshot(
            positions=tuple(
                Position(symbol=s, quantity=D(n), average_entry_price=D(PRICES[s]), as_of=now)
                for s, n in held.items()
            ),
            orders=orders,
            as_of=now,
        ),
        quotes={s: q(s, p, now) for s, p in PRICES.items()},
    )


def order(symbol: str, at: datetime, *, is_open: bool = False) -> OrderActivity:
    return OrderActivity(
        client_order_id=f"c-{symbol}-{at.timestamp()}",
        symbol=symbol,
        side=Side.BUY,
        quantity=D(5),
        filled_quantity=D(0) if is_open else D(5),
        limit_price=D(PRICES[symbol]),
        submitted_at=at,
        is_open=is_open,
    )


def test_weights_are_half_the_account_and_inside_the_policy() -> None:
    assert sum(w for _, w in CORE_WEIGHTS) == D("0.50")
    for sym, w in CORE_WEIGHTS:
        assert sym in PAPER_LIMITS.allowlist
        assert w < PAPER_LIMITS.max_position_pct_equity


def test_first_buy_is_the_furthest_below_target_and_inside_the_order_cap() -> None:
    chosen = decide(view(), C)
    assert chosen is not None
    assert chosen.proposed_by == CORE_HOLD
    assert chosen.intent.side is Side.BUY
    cap = min(D(100000) * PAPER_LIMITS.max_order_pct_equity, PAPER_LIMITS.max_order_notional)
    assert chosen.intent.quantity * chosen.intent.limit_price <= cap


def test_tops_up_only_the_remaining_gap() -> None:
    # SPY target 18,000; holding 29 x 600 = 17,400 is within 5%, so nothing for SPY.
    others = {"QQQ": "28", "DIA": "20", "IWM": "39"}
    assert decide(view(held={"SPY": "29", **others}), C) is None
    # Holding 25 x 600 = 15,000: buy about 3,000 more, not a full order.
    chosen = decide(view(held={"SPY": "25", **others}), C)
    assert chosen is not None
    assert chosen.symbol == "SPY"
    assert chosen.intent.quantity == 4  # 3,000 / 600.01 rounded down


def test_never_sells_even_far_above_target() -> None:
    chosen = decide(view(held={"SPY": "40", "QQQ": "28", "DIA": "20", "IWM": "39"}), C)
    assert chosen is None


def test_skips_symbols_with_open_or_recent_orders() -> None:
    recent = (order("SPY", NOW - timedelta(seconds=30)), order("QQQ", NOW, is_open=True))
    chosen = decide(view(orders=recent), C)
    assert chosen is not None
    assert chosen.symbol in {"DIA", "IWM"}


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 12, 9, 14, 40, tzinfo=UTC),  # 09:40 ET, before 09:45
        datetime(2026, 12, 9, 20, 31, tzinfo=UTC),  # 15:31 ET, last 30 minutes
    ],
)
def test_quiet_outside_its_hours(now: datetime) -> None:
    assert decide(view(now=now), C) is None


def test_respects_gross_room() -> None:
    assert decide(view(long_value="90000"), C) is None
    chosen = decide(view(long_value="89000"), C)
    assert chosen is not None
    assert chosen.intent.quantity * chosen.intent.limit_price <= D(1000)


def test_stale_quotes_mean_no_trade() -> None:
    v = view()
    stale = {
        s: x.model_copy(update={"as_of": NOW - timedelta(seconds=10)}) for s, x in v.quotes.items()
    }
    assert (
        decide(
            CoreView(
                now=NOW, session=SESSION, account=v.account, snapshot=v.snapshot, quotes=stale
            ),
            C,
        )
        is None
    )


def test_core_params_refuse_a_weight_over_the_position_cap() -> None:
    tight = FIXED_LIMITS.model_copy(update={"max_position_pct_equity": D("0.10")})
    with pytest.raises(ValueError, match="does not fit"):
        core_params(tight)


def test_momentum_leaves_core_holdings_alone_at_the_close() -> None:
    """Momentum's exits never sell the long-term holdings, even late in the day."""
    p = replace(momentum_params(PAPER_LIMITS), leave_alone=C.symbols)
    late = datetime(2026, 12, 9, 20, 50, tzinfo=UTC)  # 15:50 ET: flatten time
    bars = {s: tuple(five_minute_bars(s, OPEN, falling(70))) for s in ("SPY", "AAPL")}
    snap = BrokerSnapshot(
        positions=(
            Position(symbol="SPY", quantity=D(30), average_entry_price=D(600), as_of=late),
            Position(symbol="AAPL", quantity=D(10), average_entry_price=D(100), as_of=late),
        ),
        orders=(),
        as_of=late,
    )
    v = MomentumView(
        now=late,
        session=SESSION,
        account=AccountSnapshot(
            equity=D(100000), settled_cash=D(81000), long_market_value=D(19000), as_of=late
        ),
        snapshot=snap,
        quotes={"SPY": q("SPY", "600", late), "AAPL": q("AAPL", "100", late)},
        bars=bars,
    )
    chosen = momentum.decide(v, p)
    assert chosen is not None
    assert chosen.symbol == "AAPL"
    assert chosen.intent.side is Side.SELL
    only_core = replace(v, snapshot=snap.model_copy(update={"positions": snap.positions[:1]}))
    assert momentum.decide(only_core, p) is None
