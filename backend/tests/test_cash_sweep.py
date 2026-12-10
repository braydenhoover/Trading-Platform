"""D-057: the SGOV cash sweep parks spare cash and frees it for trades."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tests.fixed_limits import FIXED_LIMITS
from tradeplat.domain import (
    AccountSnapshot,
    BrokerSnapshot,
    MarketSession,
    OrderActivity,
    Position,
    Quote,
    Side,
)
from tradeplat.execution.strategy_runner import momentum_params, sweep_params
from tradeplat.risk.limits import PAPER_LIMITS
from tradeplat.strategy.cash_sweep import CASH_SWEEP, SweepView, decide, target

D = Decimal
OPEN = datetime(2026, 12, 9, 14, 30, tzinfo=UTC)
CLOSE = datetime(2026, 12, 9, 21, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)  # 11:00 ET
SESSION = MarketSession(session_date=NOW.date(), open_at=OPEN, close_at=CLOSE, fetched_at=NOW)
P = sweep_params(PAPER_LIMITS)
PRICE = D("100.50")


def q(at: datetime = NOW) -> Quote:
    return Quote(
        symbol="SGOV", bid=PRICE - D("0.01"), ask=PRICE + D("0.01"), previous_close=PRICE, as_of=at
    )


def view(
    *,
    sgov: int = 0,
    other_long: str = "50000",
    core_shortfall: str | None = "0",
    orders: tuple[OrderActivity, ...] = (),
    now: datetime = NOW,
    quote: Quote | None = None,
) -> SweepView:
    value = D(sgov) * PRICE
    long_value = D(other_long) + value
    return SweepView(
        now=now,
        session=SESSION,
        account=AccountSnapshot(
            equity=D(100000),
            settled_cash=D(100000) - long_value,
            long_market_value=long_value,
            as_of=now,
        ),
        snapshot=BrokerSnapshot(
            positions=(
                (Position(symbol="SGOV", quantity=D(sgov), average_entry_price=PRICE, as_of=now),)
                if sgov
                else ()
            ),
            orders=orders,
            as_of=now,
        ),
        quotes={"SGOV": quote or q(now)},
        core_shortfall=None if core_shortfall is None else D(core_shortfall),
    )


def sgov_order(at: datetime, side: Side = Side.BUY, *, is_open: bool = False) -> OrderActivity:
    return OrderActivity(
        client_order_id=f"c-{at.timestamp()}-{side.value}",
        symbol="SGOV",
        side=side,
        quantity=D(10),
        limit_price=PRICE,
        submitted_at=at,
        is_open=is_open,
    )


def test_sgov_is_the_policy_sweep_but_never_traded_by_momentum() -> None:
    assert PAPER_LIMITS.cash_sweep_symbol == "SGOV"
    assert "SGOV" not in momentum_params(PAPER_LIMITS).symbols


def test_cap_stays_under_sgovs_own_position_limit() -> None:
    assert PAPER_LIMITS.cash_sweep_max_position_pct_equity is not None
    assert PAPER_LIMITS.cash_sweep_max_position_notional is not None
    assert P.cap_pct_equity < PAPER_LIMITS.cash_sweep_max_position_pct_equity
    assert P.cap_notional < PAPER_LIMITS.cash_sweep_max_position_notional


def test_target_leaves_a_reserve_for_one_order() -> None:
    # 90k gross room - 70k other long - 5k reserve = 15k, under the 18k cap.
    assert target(view(other_long="70000"), P, D(0)) == D("15000")
    # Core held (50k), nothing else: 90 - 50 - 5 = 35k, capped at 95% of 35k.
    assert target(view(other_long="50000"), P, D(0)) == D("33250")
    # Room the core still needs is left alone.
    assert target(view(other_long="40000", core_shortfall="30000"), P, D(0)) == D("15000")


def test_parks_spare_cash_in_order_sized_pieces() -> None:
    chosen = decide(view(), P)
    assert chosen is not None
    assert chosen.proposed_by == CASH_SWEEP
    assert chosen.intent.side is Side.BUY
    assert chosen.intent.quantity * chosen.intent.limit_price <= D("4500")


def test_sells_when_momentum_needs_the_room() -> None:
    # Holding ~18k of SGOV; momentum bought so other long is 70k: target 15k.
    chosen = decide(view(sgov=179, other_long="70000"), P)
    assert chosen is not None
    assert chosen.intent.side is Side.SELL
    assert chosen.intent.limit_price == PRICE - D("0.01")
    sold = chosen.intent.quantity * PRICE
    assert D("2900") < sold < D("3100")  # back down to about 15k


def test_sells_everything_if_there_is_no_room() -> None:
    chosen = decide(view(sgov=100, other_long="90000"), P)
    assert chosen is not None
    assert chosen.intent.side is Side.SELL
    assert chosen.intent.quantity == 100


def test_small_differences_cause_no_trade() -> None:
    assert decide(view(sgov=325), P) is None  # 32,662 vs 33,250: under $1k apart


def test_fails_closed_without_core_or_quote() -> None:
    assert decide(view(core_shortfall=None), P) is None
    stale = q(NOW - timedelta(seconds=10))
    assert decide(view(quote=stale), P) is None


def test_one_order_at_a_time_with_spacing() -> None:
    assert decide(view(orders=(sgov_order(NOW, is_open=True),)), P) is None
    assert decide(view(orders=(sgov_order(NOW - timedelta(seconds=60)),)), P) is None
    assert decide(view(orders=(sgov_order(NOW - timedelta(minutes=3)),)), P) is not None


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 12, 9, 14, 40, tzinfo=UTC),  # 09:40 ET
        datetime(2026, 12, 9, 20, 31, tzinfo=UTC),  # 15:31 ET
    ],
)
def test_quiet_outside_its_hours(now: datetime) -> None:
    assert decide(view(now=now), P) is None


def test_sweep_params_need_sgov_as_the_policy_sweep() -> None:
    with pytest.raises(ValueError, match="not the policy's cash sweep symbol"):
        sweep_params(
            FIXED_LIMITS.model_copy(
                update={
                    "cash_sweep_symbol": None,
                    "cash_sweep_max_position_pct_equity": None,
                    "cash_sweep_max_position_notional": None,
                }
            )
        )
