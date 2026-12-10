"""Phase 2: the risk engine enforces RISK_POLICY, is pure, and fails closed.

The baseline below passes every check. Each test changes one thing and asserts
exactly which checks fail, so a check that silently stops firing is caught.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

from tests.fixed_limits import FIXED_LIMITS
from tradeplat.domain import (
    AccountSnapshot,
    Asset,
    BrokerSnapshot,
    MarketSession,
    OrderActivity,
    OrderProposal,
    OrderRequest,
    Position,
    Quote,
    Side,
)
from tradeplat.risk import CHECKS, KILL_SWITCH_CHECKS, RiskAssessment, RiskInputs, RiskState, assess
from tradeplat.risk import engine as engine_mod

# The boundary tests below use fixed limits (the original M1 values), so they
# test the engine's logic and do not move when RISK_POLICY does.
ENGINE_TEST_LIMITS = FIXED_LIMITS

# Wednesday 2026-12-09, 10:00 ET (EST, UTC-5).
NOW = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
PID = UUID("00000000-0000-4000-8000-000000000002")
D = Decimal


def proposal(**kw: Any) -> OrderProposal:
    fields: dict[str, Any] = {
        "proposal_id": PID,
        "proposed_by": "operator",
        "created_at": NOW,
        "symbol": "AAPL",
        "side": "buy",
        "quantity": D("10"),
        "limit_price": D("187.25"),
    }
    fields.update(kw)
    return OrderProposal(**fields)


def account(**kw: Any) -> AccountSnapshot:
    fields: dict[str, Any] = {
        "equity": D("100000"),
        "settled_cash": D("100000"),
        "long_market_value": D("0"),
        "as_of": NOW - timedelta(seconds=10),
    }
    fields.update(kw)
    return AccountSnapshot(**fields)


def quote(**kw: Any) -> Quote:
    fields: dict[str, Any] = {
        "symbol": "AAPL",
        "bid": D("187.20"),
        "ask": D("187.30"),
        "previous_close": D("186.00"),
        "as_of": NOW - timedelta(seconds=1),
    }
    fields.update(kw)
    return Quote(**fields)


def asset(**kw: Any) -> Asset:
    fields: dict[str, Any] = {
        "symbol": "AAPL",
        "name": "Apple Inc. Common Stock",
        "asset_class": "us_equity",
        "exchange": "NASDAQ",
        "status": "active",
        "tradable": True,
        "as_of": NOW - timedelta(seconds=10),
    }
    fields.update(kw)
    return Asset(**fields)


def session(**kw: Any) -> MarketSession:
    fields: dict[str, Any] = {
        "session_date": date(2026, 12, 9),
        "open_at": datetime(2026, 12, 9, 14, 30, tzinfo=UTC),  # 09:30 ET
        "close_at": datetime(2026, 12, 9, 21, 0, tzinfo=UTC),  # 16:00 ET
        "fetched_at": datetime(2026, 12, 9, 13, 0, tzinfo=UTC),  # 08:00 ET
    }
    fields.update(kw)
    return MarketSession(**fields)


def state(**kw: Any) -> RiskState:
    fields: dict[str, Any] = {
        "kill_switch_set": False,
        "last_reconciliation_passed_at": NOW - timedelta(minutes=1),
        "start_of_day_equity": D("100000"),
        "start_of_week_equity": D("100000"),
        "peak_end_of_day_equity": D("100000"),
        "consecutive_losing_round_trips": 0,
        "consecutive_submit_failures": 0,
    }
    fields.update(kw)
    return RiskState(**fields)


def position(symbol: str = "AAPL", qty: str = "10") -> Position:
    return Position(symbol=symbol, quantity=D(qty), average_entry_price=D("180"), as_of=NOW)


_n = 0


def order(**kw: Any) -> OrderActivity:
    global _n
    _n += 1
    fields: dict[str, Any] = {
        "client_order_id": f"o-{_n}",
        "symbol": "MSFT",
        "side": "buy",
        "quantity": D("1"),
        "limit_price": D("100"),
        "submitted_at": NOW - timedelta(hours=1),
        "is_open": False,
    }
    fields.update(kw)
    return OrderActivity(**fields)


def broker(
    positions: tuple[Position, ...] = (), orders: tuple[OrderActivity, ...] = (), **kw: Any
) -> BrokerSnapshot:
    fields: dict[str, Any] = {
        "positions": positions,
        "orders": orders,
        "as_of": NOW - timedelta(seconds=10),
    }
    fields.update(kw)
    return BrokerSnapshot(**fields)


def inputs(**kw: Any) -> RiskInputs:
    fields: dict[str, Any] = {
        "account": account(),
        "broker": broker(),
        "quote": quote(),
        "asset": asset(),
        "session": session(),
        "state": state(),
    }
    fields.update(kw)
    return RiskInputs(**fields)


def run(
    p: OrderProposal | None = None, i: RiskInputs | None = None, now: datetime = NOW
) -> RiskAssessment:
    return assess(p or proposal(), i or inputs(), now=now, limits=ENGINE_TEST_LIMITS)


def failed(a: RiskAssessment) -> set[str]:
    return {c.name for c in a.decision.checks if not c.passed}


def detail(a: RiskAssessment, name: str) -> str:
    return next(c.detail for c in a.decision.checks if c.name == name)


def assert_only(a: RiskAssessment, *names: str) -> None:
    assert failed(a) == set(names), [(c.name, c.detail) for c in a.decision.checks if not c.passed]
    assert not a.decision.approved


# ---------- baseline ----------


def test_baseline_buy_is_approved_and_every_check_ran() -> None:
    a = run()
    assert failed(a) == set()
    assert a.decision.approved
    assert a.kill_switch_reasons == ()
    assert [c.name for c in a.decision.checks] == [name for name, _ in CHECKS]
    assert a.decision.proposal_id == PID
    assert a.decision.decided_at == NOW
    # An approved decision is what lets an order request exist.
    OrderRequest.from_approved(proposal(), a.decision)


def test_baseline_sell_is_approved() -> None:
    p = proposal(side="sell", quantity=D("10"), limit_price=D("187.20"))
    a = run(p, inputs(broker=broker(positions=(position(qty="10"),))))
    assert failed(a) == set()


def test_check_names_are_unique() -> None:
    names = [n for n, _ in CHECKS]
    assert len(names) == len(set(names))
    assert set(names) >= KILL_SWITCH_CHECKS


# ---------- fail closed on missing input ----------


@pytest.mark.parametrize("missing", ["account", "broker", "quote", "asset", "session", "state"])
def test_missing_input_rejects(missing: str) -> None:
    a = run(i=inputs(**{missing: None}))
    assert not a.decision.approved
    assert failed(a)
    assert all("missing input" in c.detail for c in a.decision.checks if not c.passed)
    assert a.kill_switch_reasons == ()


def test_no_inputs_at_all_rejects() -> None:
    a = assess(proposal(), RiskInputs(), now=NOW, limits=ENGINE_TEST_LIMITS)
    assert not a.decision.approved
    # Only checks that need no input can pass.
    assert {c.name for c in a.decision.checks if c.passed} <= {
        "limit_day_only",
        "whole_shares",
        "max_shares_per_order",
        "long_only",  # a buy needs no position input
    }


@pytest.mark.parametrize(
    ("field", "check"),
    [
        ("last_reconciliation_passed_at", "reconciliation_fresh"),
        ("start_of_day_equity", "daily_loss_limit"),
        ("start_of_week_equity", "weekly_loss_limit"),
        ("peak_end_of_day_equity", "drawdown_limit"),
    ],
)
def test_missing_state_field_rejects_without_tripping(field: str, check: str) -> None:
    a = run(i=inputs(state=state(**{field: None})))
    assert_only(a, check)
    assert "missing input" in detail(a, check)
    assert a.kill_switch_reasons == ()


def test_bug_inside_a_check_rejects(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(ctx: object) -> str:
        raise ZeroDivisionError

    patched = tuple((n, boom if n == "price_collar" else f) for n, f in CHECKS)
    monkeypatch.setattr(engine_mod, "CHECKS", patched)
    a = run()
    assert_only(a, "price_collar")
    assert detail(a, "price_collar") == "internal error: ZeroDivisionError"


def test_naive_now_is_refused() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        assess(proposal(), inputs(), now=NOW.replace(tzinfo=None))


# ---------- freshness ----------


@pytest.mark.parametrize(
    ("make", "check", "max_age"),
    [
        (lambda t: inputs(account=account(as_of=t)), "account_fresh", timedelta(seconds=60)),
        (lambda t: inputs(broker=broker(as_of=t)), "positions_fresh", timedelta(seconds=60)),
        (lambda t: inputs(quote=quote(as_of=t)), "quote_fresh", timedelta(seconds=5)),
        (
            lambda t: inputs(state=state(last_reconciliation_passed_at=t)),
            "reconciliation_fresh",
            timedelta(minutes=5),
        ),
    ],
)
def test_freshness_limits(make: Any, check: str, max_age: timedelta) -> None:
    assert failed(run(i=make(NOW - max_age))) == set()
    assert_only(run(i=make(NOW - max_age - timedelta(milliseconds=1))), check)
    # Stamped in the future beyond clock skew: bad data, reject.
    assert failed(run(i=make(NOW + timedelta(seconds=2)))) == set()
    assert_only(run(i=make(NOW + timedelta(seconds=3))), check)


def test_calendar_from_another_day_rejects() -> None:
    assert_only(run(i=inputs(session=session(session_date=date(2026, 12, 8)))), "calendar_current")


def test_calendar_fetched_yesterday_rejects() -> None:
    s = session(fetched_at=datetime(2026, 12, 9, 4, 0, tzinfo=UTC))  # 23:00 ET on the 8th
    assert_only(run(i=inputs(session=s)), "calendar_current")


# ---------- kill switch and loss limits ----------


def test_kill_switch_set_rejects_everything() -> None:
    a = run(i=inputs(state=state(kill_switch_set=True)))
    assert_only(a, "kill_switch_clear")
    # Already set: not a new reason to set it.
    assert a.kill_switch_reasons == ()


@pytest.mark.parametrize(
    ("baseline_field", "check", "baseline", "breach_equity", "ok_equity"),
    [
        ("start_of_day_equity", "daily_loss_limit", "100000", "98000", "98000.01"),
        ("start_of_week_equity", "weekly_loss_limit", "100000", "95000", "95000.01"),
        ("peak_end_of_day_equity", "drawdown_limit", "100000", "90000", "90000.01"),
    ],
)
def test_loss_limits_reject_and_trip_kill_switch(
    baseline_field: str, check: str, baseline: str, breach_equity: str, ok_equity: str
) -> None:
    # Other baselines sit low so only the one under test can breach.
    low = {
        "start_of_day_equity": D("1"),
        "start_of_week_equity": D("1"),
        "peak_end_of_day_equity": D("1"),
        baseline_field: D(baseline),
    }
    ok = run(i=inputs(state=state(**low), account=account(equity=D(ok_equity))))
    assert check not in failed(ok)
    assert ok.kill_switch_reasons == ()

    a = run(i=inputs(state=state(**low), account=account(equity=D(breach_equity))))
    assert check in failed(a)
    assert not a.decision.approved
    assert len(a.kill_switch_reasons) == 1
    assert a.kill_switch_reasons[0].startswith(f"{check}:")


def test_losing_streak_trips_at_five() -> None:
    assert failed(run(i=inputs(state=state(consecutive_losing_round_trips=4)))) == set()
    a = run(i=inputs(state=state(consecutive_losing_round_trips=5)))
    assert_only(a, "losing_streak_limit")
    assert a.kill_switch_reasons[0].startswith("losing_streak_limit:")


def test_submit_failures_trip_at_three() -> None:
    assert failed(run(i=inputs(state=state(consecutive_submit_failures=2)))) == set()
    a = run(i=inputs(state=state(consecutive_submit_failures=3)))
    assert_only(a, "submit_failure_limit")
    assert a.kill_switch_reasons[0].startswith("submit_failure_limit:")


def test_ordinary_rejections_never_trip_the_kill_switch() -> None:
    a = run(i=inputs(asset=asset(exchange="OTC")))
    assert_only(a, "symbol_allowed")
    assert a.kill_switch_reasons == ()


# ---------- instrument and order shape ----------


# Instrument universe (D-058): no symbol list; any active, tradable US equity on a
# major exchange whose name is not a leveraged/inverse fund, warrant, and so on.


@pytest.mark.parametrize(
    ("symbol", "exchange", "name"),
    [
        ("AAPL", "NASDAQ", "Apple Inc. Common Stock"),
        ("TSLA", "NASDAQ", "Tesla, Inc. Common Stock"),
        ("BRK.B", "NYSE", "Berkshire Hathaway Inc. Class B"),
        ("SPY", "ARCA", "SPDR S&P 500 ETF Trust"),
        ("DIA", "NYSEARCA", "SPDR Dow Jones Industrial Average ETF Trust"),
        ("IWM", "ARCA", "iShares Russell 2000 ETF"),
        ("QQQ", "NASDAQ", "Invesco QQQ Trust, Series 1"),
        ("SGOV", "ARCA", "iShares 0-3 Month Treasury Bond ETF"),
        ("VGSH", "NASDAQ", "Vanguard Short-Term Treasury ETF"),
        ("IMO", "AMEX", "Imperial Oil Limited Common Stock"),
        ("CBOE", "BATS", "Cboe Global Markets, Inc. Common Stock"),
    ],
)
def test_major_exchange_stocks_and_etfs_pass(symbol: str, exchange: str, name: str) -> None:
    p = proposal(symbol=symbol)
    i = inputs(quote=quote(symbol=symbol), asset=asset(symbol=symbol, exchange=exchange, name=name))
    a = run(p, i)
    assert "symbol_allowed" not in failed(a), detail(a, "symbol_allowed")
    assert detail(a, "symbol_allowed") == f"{symbol} on {exchange}"


@pytest.mark.parametrize("exchange", ["OTC", "TXSE", "CRYPTO", "INDEX", "", "nyse"])
def test_other_exchanges_rejected(exchange: str) -> None:
    a = run(i=inputs(asset=asset(exchange=exchange)))
    assert_only(a, "symbol_allowed")
    assert "not a major exchange" in detail(a, "symbol_allowed")


@pytest.mark.parametrize(
    "name",
    [
        "ProShares UltraPro QQQ",
        "ProShares UltraPro Short QQQ",
        "ProShares Ultra S&P500",
        "Direxion Daily Semiconductor Bull 3X Shares",
        "Direxion Daily Small Cap Bear 3X Shares",
        "GraniteShares 2x Long NVDA Daily ETF",
        "Tesla 1.5x Daily ETF",
        "ProShares Short S&P500",
        "AXS 1.25X NVDA Bear Daily ETF",
        "Some Fund -1x Inverse ETF",
        "Leveraged Shares Fund",
        "ProShares VIX Short-Term Futures ETF",
        "iPath S&P 500 VIX Short-Term Futures ETN",
        "Volatility Shares Trust",
        "Acme Corp Warrants",
        "Acme Acquisition Corp Units",
        "Acme Corp Rights",
        "Acme Corp 6.50% Senior Notes due 2030",
        "Acme Corp Depositary Shares, each representing 1/1000th of a Series A Preferred",
    ],
)
def test_leveraged_inverse_and_non_common_names_rejected(name: str) -> None:
    a = run(i=inputs(asset=asset(name=name)))
    assert_only(a, "symbol_allowed")
    assert "matches excluded pattern" in detail(a, "symbol_allowed")


@pytest.mark.parametrize(
    "change",
    [
        {"asset_class": "us_option"},
        {"asset_class": "crypto"},
        {"status": "inactive"},
        {"tradable": False},
    ],
)
def test_non_equity_inactive_or_untradable_rejected(change: dict[str, Any]) -> None:
    a = run(i=inputs(asset=asset(**change)))
    assert_only(a, "symbol_allowed")


def test_asset_for_another_symbol_rejects() -> None:
    a = run(i=inputs(asset=asset(symbol="MSFT")))
    assert {"asset_fresh", "symbol_allowed"} == failed(a)


def test_stale_or_future_asset_rejects() -> None:
    assert_only(run(i=inputs(asset=asset(as_of=NOW - timedelta(seconds=61)))), "asset_fresh")
    assert failed(run(i=inputs(asset=asset(as_of=NOW - timedelta(seconds=60))))) == set()
    assert_only(run(i=inputs(asset=asset(as_of=NOW + timedelta(seconds=3)))), "asset_fresh")


def test_quote_for_another_symbol_rejects() -> None:
    a = run(i=inputs(quote=quote(symbol="MSFT")))
    assert {"quote_fresh", "min_price", "price_collar", "previous_close_band"} <= failed(a)
    assert not a.decision.approved


def test_fractional_shares_rejected() -> None:
    assert_only(run(proposal(quantity=D("1.5"))), "whole_shares")
    assert failed(run(proposal(quantity=D("10.000")))) == set()


def test_max_shares_per_order() -> None:
    # Other caps also fire at this size, so assert only on this check.
    q = quote(bid=D("5.00"), ask=D("5.00"), previous_close=D("5.00"))
    p500 = proposal(quantity=D("500"), limit_price=D("5.00"))
    assert "max_shares_per_order" not in failed(run(p500, inputs(quote=q)))
    p501 = proposal(quantity=D("501"), limit_price=D("5.00"))
    assert "max_shares_per_order" in failed(run(p501, inputs(quote=q)))


def test_min_price() -> None:
    q = quote(bid=D("4.98"), ask=D("4.99"), previous_close=D("4.99"))
    assert_only(run(proposal(limit_price=D("4.99")), inputs(quote=q)), "min_price")
    q5 = quote(bid=D("5.00"), ask=D("5.00"), previous_close=D("5.00"))
    assert failed(run(proposal(limit_price=D("5.00")), inputs(quote=q5))) == set()


def test_buy_price_collar() -> None:
    # Midpoint 187.25; cap 189.1225. Previous close moved so the band does not interfere.
    i = inputs(quote=quote(previous_close=D("187.25")))
    assert failed(run(proposal(quantity=D("1"), limit_price=D("189.1225")), i)) == set()
    assert_only(run(proposal(quantity=D("1"), limit_price=D("189.13")), i), "price_collar")


def test_sell_price_collar() -> None:
    i = inputs(
        quote=quote(previous_close=D("187.25")), broker=broker(positions=(position(qty="10"),))
    )
    # Midpoint 187.25; floor 185.3775.
    ok = proposal(side="sell", quantity=D("1"), limit_price=D("185.3775"))
    assert failed(run(ok, i)) == set()
    low = proposal(side="sell", quantity=D("1"), limit_price=D("185.37"))
    assert_only(run(low, i), "price_collar")


def test_previous_close_band() -> None:
    # Quote and limit agree with each other but are 11% above the previous close.
    q = quote(bid=D("199.99"), ask=D("200.01"), previous_close=D("180"))
    a = run(proposal(quantity=D("1"), limit_price=D("200")), inputs(quote=q))
    assert_only(a, "previous_close_band")
    q_ok = quote(bid=D("197.99"), ask=D("198.01"), previous_close=D("180"))
    assert failed(run(proposal(quantity=D("1"), limit_price=D("198")), inputs(quote=q_ok))) == set()


# ---------- trading window ----------


def _at_et(hour: int, minute: int, second: int = 0) -> datetime:
    # 2026-12-09 is EST (UTC-5).
    return datetime(2026, 12, 9, hour + 5, minute, second, tzinfo=UTC)


def _fresh_inputs(now: datetime, **kw: Any) -> RiskInputs:
    fields: dict[str, Any] = {
        "account": account(as_of=now),
        "broker": broker(as_of=now),
        "quote": quote(as_of=now),
        "asset": asset(as_of=now),
        "state": state(last_reconciliation_passed_at=now),
    }
    return inputs(**{**fields, **kw})


@pytest.mark.parametrize(
    ("t", "ok"),
    [
        (_at_et(9, 34, 59), False),
        (_at_et(9, 35), True),
        (_at_et(12, 0), True),
        (_at_et(15, 55), True),
        (_at_et(15, 55, 1), False),
        (_at_et(16, 30), False),
    ],
)
def test_trading_window_regular_day(t: datetime, ok: bool) -> None:
    a = run(i=_fresh_inputs(t), now=t)
    assert failed(a) == (set() if ok else {"trading_window"})


@pytest.mark.parametrize(("t", "ok"), [(_at_et(12, 55), True), (_at_et(12, 55, 1), False)])
def test_trading_window_early_close(t: datetime, ok: bool) -> None:
    s = session(close_at=datetime(2026, 12, 9, 18, 0, tzinfo=UTC))  # 13:00 ET
    a = run(i=_fresh_inputs(t, session=s), now=t)
    assert failed(a) == (set() if ok else {"trading_window"})


def test_trading_window_respects_dst() -> None:
    # 2026-07-01 is EDT (UTC-4): 09:35 ET is 13:35 UTC.
    day = date(2026, 7, 1)
    s = session(
        session_date=day,
        open_at=datetime(2026, 7, 1, 13, 30, tzinfo=UTC),
        close_at=datetime(2026, 7, 1, 20, 0, tzinfo=UTC),
        fetched_at=datetime(2026, 7, 1, 12, 0, tzinfo=UTC),
    )
    early = datetime(2026, 7, 1, 13, 34, tzinfo=UTC)
    on_time = datetime(2026, 7, 1, 13, 35, tzinfo=UTC)
    assert_only(run(i=_fresh_inputs(early, session=s), now=early), "trading_window")
    assert failed(run(i=_fresh_inputs(on_time, session=s), now=on_time)) == set()


def test_wrong_calendar_cannot_widen_the_window() -> None:
    # A bad calendar claiming a 04:00-20:00 ET session still cannot trade at 08:00 ET.
    s = session(
        open_at=datetime(2026, 12, 9, 9, 0, tzinfo=UTC),
        close_at=datetime(2026, 12, 10, 1, 0, tzinfo=UTC),
        fetched_at=datetime(2026, 12, 9, 12, 0, tzinfo=UTC),
    )
    t = _at_et(8, 0)
    assert_only(run(i=_fresh_inputs(t, session=s), now=t), "trading_window")


# ---------- sizing and exposure ----------


def test_order_notional_cap_is_the_dollar_cap_on_a_large_account() -> None:
    # 2% of 100,000 = 2,000; the $2,000 cap binds equally. Use 200,000 equity: 2% = 4,000.
    i = inputs(account=account(equity=D("200000")))
    p = proposal(quantity=D("11"), limit_price=D("187.25"))  # 2,059.75
    assert_only(run(p, i), "max_order_notional")


def test_order_notional_cap_is_two_percent_on_a_small_account() -> None:
    i = inputs(
        account=account(equity=D("50000"), settled_cash=D("50000")),
        state=state(
            start_of_day_equity=D("50000"),
            start_of_week_equity=D("50000"),
            peak_end_of_day_equity=D("50000"),
        ),
    )
    assert failed(run(proposal(quantity=D("5")), i)) == set()  # 936.25 <= 1,000
    assert_only(run(proposal(quantity=D("6")), i), "max_order_notional")  # 1,123.50


def test_non_positive_equity_rejects() -> None:
    a = run(i=inputs(account=account(equity=D("0"))))
    assert "max_order_notional" in failed(a)
    assert not a.decision.approved


def test_sell_more_than_held_is_rejected() -> None:
    i = inputs(broker=broker(positions=(position(qty="5"),)))
    p = proposal(side="sell", quantity=D("6"), limit_price=D("187.20"))
    assert_only(run(p, i), "long_only")


def test_sell_with_no_position_is_a_short_and_rejected() -> None:
    p = proposal(side="sell", quantity=D("1"), limit_price=D("187.20"))
    assert_only(run(p), "long_only")


def test_open_sells_reduce_what_can_be_sold() -> None:
    pending = order(
        symbol="AAPL",
        side="sell",
        quantity=D("8"),
        is_open=True,
        limit_price=D("190"),
        submitted_at=NOW - timedelta(minutes=5),
    )
    i = inputs(broker=broker(positions=(position(qty="10"),), orders=(pending,)))
    p = proposal(side="sell", quantity=D("3"), limit_price=D("187.20"))
    assert_only(run(p, i), "long_only")


def test_position_cap() -> None:
    # 50 shares held at 187.25 = 9,362.50; + 1,872.50 = 11,235 > 10,000.
    i = inputs(
        broker=broker(positions=(position(qty="50"),)),
        account=account(long_market_value=D("9362.50")),
    )
    assert_only(run(i=i), "max_position")
    # 40 held = 7,490; + 1,872.50 = 9,362.50 <= 10,000.
    i_ok = inputs(
        broker=broker(positions=(position(qty="40"),)), account=account(long_market_value=D("7490"))
    )
    assert failed(run(i=i_ok)) == set()


def test_cash_sweep_symbol_has_its_own_position_cap() -> None:
    """D-057: only the policy's cash-sweep symbol gets the higher cap."""
    sweep = ENGINE_TEST_LIMITS.model_copy(
        update={
            "cash_sweep_symbol": "AAPL",
            "cash_sweep_max_position_pct_equity": D("0.35"),
            "cash_sweep_max_position_notional": D("35000"),
        }
    )
    held = inputs(
        broker=broker(positions=(position(qty="50"),)),
        account=account(long_market_value=D("9362.50")),
    )
    assert failed(assess(proposal(), held, now=NOW, limits=sweep)) == set()
    assert_only(run(i=held), "max_position")  # same order, normal cap: rejected
    assert sweep.position_cap("AAPL", D("100000")) == D("35000")
    assert sweep.position_cap("MSFT", D("100000")) == ENGINE_TEST_LIMITS.max_position_notional


def test_position_cap_counts_open_buys() -> None:
    pending = order(
        symbol="AAPL",
        quantity=D("45"),
        limit_price=D("187"),
        is_open=True,
        submitted_at=NOW - timedelta(minutes=5),
    )
    i = inputs(broker=broker(orders=(pending,)))
    assert_only(run(i=i), "max_position")


def test_gross_exposure_cap() -> None:
    i = inputs(account=account(long_market_value=D("48500")))
    assert_only(run(i=i), "max_gross_exposure")  # 48,500 + 1,872.50 > 50,000
    i_ok = inputs(account=account(long_market_value=D("48000")))
    assert failed(run(i=i_ok)) == set()


def test_sells_skip_buy_only_caps() -> None:
    i = inputs(
        account=account(long_market_value=D("60000"), settled_cash=D("0")),
        broker=broker(positions=(position(qty="10"),)),
    )
    p = proposal(side="sell", quantity=D("10"), limit_price=D("187.20"))
    assert failed(run(p, i)) == set()


def test_max_open_positions() -> None:
    names = ["SPY", "QQQ", "IWM", "DIA", "MSFT", "GOOGL", "AMZN", "NVDA"]
    held = tuple(position(s, "1") for s in names)
    assert_only(run(i=inputs(broker=broker(positions=held))), "max_open_positions")
    # Adding to a name already held is fine.
    held_aapl = (*held[:7], position("AAPL", "1"))
    assert failed(run(i=inputs(broker=broker(positions=held_aapl)))) == set()


def test_settled_cash_no_margin() -> None:
    assert_only(run(i=inputs(account=account(settled_cash=D("1872.49")))), "settled_cash")
    assert failed(run(i=inputs(account=account(settled_cash=D("1872.50"))))) == set()


def test_settled_cash_counts_open_buys() -> None:
    pending = order(quantity=D("10"), limit_price=D("100"), is_open=True)
    i = inputs(account=account(settled_cash=D("2500")), broker=broker(orders=(pending,)))
    assert_only(run(i=i), "settled_cash")  # 1,000 + 1,872.50 > 2,500


def test_negative_settled_cash_rejects_buys() -> None:
    assert_only(run(i=inputs(account=account(settled_cash=D("-1")))), "settled_cash")


# ---------- order flow ----------


def test_max_orders_per_day() -> None:
    syms = ["SPY", "QQQ", "IWM", "DIA", "MSFT"]
    done = tuple(order(symbol=syms[k % 5]) for k in range(19))
    assert failed(run(i=inputs(broker=broker(orders=done)))) == set()
    done20 = (*done, order(symbol="SPY"))
    assert_only(run(i=inputs(broker=broker(orders=done20))), "max_orders_per_day")


def test_yesterdays_orders_do_not_count() -> None:
    old = tuple(order(submitted_at=NOW - timedelta(days=1)) for _ in range(25))
    assert failed(run(i=inputs(broker=broker(orders=old)))) == set()


def test_day_boundary_is_new_york_midnight() -> None:
    # 23:30 ET on Dec 8 is 04:30 UTC on Dec 9: still yesterday in New York.
    late = datetime(2026, 12, 9, 4, 30, tzinfo=UTC)
    orders = tuple(order(symbol="AAPL", side="sell", submitted_at=late) for _ in range(4))
    assert failed(run(i=inputs(broker=broker(orders=orders)))) == set()


def test_max_orders_per_symbol_per_day() -> None:
    three = tuple(order(symbol="AAPL", side="sell") for _ in range(3))
    assert failed(run(i=inputs(broker=broker(orders=three)))) == set()
    four = (*three, order(symbol="AAPL", side="sell"))
    assert_only(run(i=inputs(broker=broker(orders=four))), "max_orders_per_symbol_per_day")


def test_max_open_orders() -> None:
    syms = ["SPY", "QQQ", "IWM", "DIA", "MSFT"]
    four = tuple(
        order(symbol=s, is_open=True, quantity=D("1"), limit_price=D("10")) for s in syms[:4]
    )
    assert failed(run(i=inputs(broker=broker(orders=four)))) == set()
    five = (*four, order(symbol=syms[4], is_open=True, quantity=D("1"), limit_price=D("10")))
    assert_only(run(i=inputs(broker=broker(orders=five))), "max_open_orders")


def test_duplicate_guard() -> None:
    recent = order(symbol="AAPL", submitted_at=NOW - timedelta(seconds=59))
    assert_only(run(i=inputs(broker=broker(orders=(recent,)))), "duplicate_guard")
    older = order(symbol="AAPL", submitted_at=NOW - timedelta(seconds=60))
    assert failed(run(i=inputs(broker=broker(orders=(older,))))) == set()
    other_side = order(symbol="AAPL", side="sell", submitted_at=NOW - timedelta(seconds=5))
    assert failed(run(i=inputs(broker=broker(orders=(other_side,))))) == set()


def test_opposite_side_guard() -> None:
    open_sell = order(
        symbol="AAPL", side="sell", is_open=True, submitted_at=NOW - timedelta(minutes=5)
    )
    assert_only(run(i=inputs(broker=broker(orders=(open_sell,)))), "opposite_side_guard")
    closed_sell = order(symbol="AAPL", side="sell", submitted_at=NOW - timedelta(minutes=5))
    assert failed(run(i=inputs(broker=broker(orders=(closed_sell,))))) == set()


# ---------- purity and determinism ----------


def test_same_inputs_same_decision() -> None:
    assert run() == run()


def test_assess_does_not_mutate_inputs() -> None:
    i = inputs(broker=broker(positions=(position(),)))
    before = i.model_dump()
    run(i=i)
    assert i.model_dump() == before


def test_decision_has_no_floats() -> None:
    from tradeplat.domain import AuditEvent, AuditEventType

    a = run()
    AuditEvent.of(
        event_type=AuditEventType.RISK_DECIDED,
        actor="risk_engine",
        correlation_id=PID,
        occurred_at=NOW,
        subject=a,
    )


def test_side_enum_roundtrip() -> None:
    assert proposal(side="sell").side is Side.SELL


# ---------- sells that reduce a position (D-034) ----------


def _holding(qty: str, **kw: Any) -> RiskInputs:
    held = position(qty=qty)
    return inputs(
        broker=broker(positions=(held,), **kw),
        account=account(long_market_value=D(qty) * D("187.25")),
    )


def test_full_exit_sell_is_exempt_from_order_notional_cap() -> None:
    # 53 shares at 187.20 = 9,921.60, far above the $2,000 buy cap: one order exits.
    p = proposal(side="sell", quantity=D("53"), limit_price=D("187.20"))
    a = run(p, _holding("53"))
    assert failed(a) == set()
    assert detail(a, "max_order_notional") == "sells exempt"


def test_sell_past_the_position_is_still_rejected() -> None:
    p = proposal(side="sell", quantity=D("54"), limit_price=D("187.20"))
    assert_only(run(p, _holding("53")), "long_only")


def test_buy_of_the_same_size_is_still_capped() -> None:
    i = _holding("0")
    assert "max_order_notional" in failed(run(proposal(quantity=D("53")), i))


def test_sells_are_exempt_from_per_symbol_daily_limit() -> None:
    four = tuple(order(symbol="AAPL", side="sell") for _ in range(4))
    p = proposal(side="sell", quantity=D("10"), limit_price=D("187.20"))
    a = run(p, _holding("10", orders=four))
    assert failed(a) == set()
    assert detail(a, "max_orders_per_symbol_per_day") == "sells exempt"


def test_buy_after_four_sells_hits_the_per_symbol_limit() -> None:
    four = tuple(order(symbol="AAPL", side="sell") for _ in range(4))
    assert_only(run(i=inputs(broker=broker(orders=four))), "max_orders_per_symbol_per_day")


@pytest.mark.parametrize(
    ("change", "check"),
    [
        ({"state": state(kill_switch_set=True)}, "kill_switch_clear"),
        ({"quote": quote(as_of=NOW - timedelta(seconds=6))}, "quote_fresh"),
    ],
)
def test_exempt_sells_still_obey_other_rules(change: dict[str, Any], check: str) -> None:
    base = _holding("53")
    p = proposal(side="sell", quantity=D("53"), limit_price=D("187.20"))
    assert_only(run(p, base.model_copy(update=change)), check)


def test_exempt_sell_still_obeys_trading_window() -> None:
    t = _at_et(16, 0)
    i = _fresh_inputs(t, broker=broker(positions=(position(qty="53"),), as_of=t))
    p = proposal(side="sell", quantity=D("53"), limit_price=D("187.20"))
    assert_only(run(p, i, now=t), "trading_window")


def test_exempt_sell_still_obeys_max_shares_per_order() -> None:
    q = quote(bid=D("10.00"), ask=D("10.00"), previous_close=D("10.00"))
    held = (position(qty="600"),)
    p = proposal(side="sell", quantity=D("501"), limit_price=D("10.00"))
    assert_only(run(p, inputs(quote=q, broker=broker(positions=held))), "max_shares_per_order")
