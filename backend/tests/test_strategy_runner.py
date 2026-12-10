"""P5-2: the strategy runner and the worker that drives it.

The runner only proposes through the pipeline, stays quiet while the switch is
set or reconciliation is stale, and the worker can be armed by a human at its prompt.
"""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tests.harness import TODAY, Clock, arm, make_broker, set_quote, tick
from tests.strategy_helpers import five_minute_bars, rising, weekday_bars
from tradeplat.brokers.base import BrokerUnavailable
from tradeplat.brokers.fake import FakeBroker
from tradeplat.domain import AuditEventType, MarketSession, Side
from tradeplat.execution.kill_switch import read_status, set_kill_switch
from tradeplat.execution.ledger import InMemoryLedger
from tradeplat.execution.pipeline import PipelineResult
from tradeplat.execution.reconcile import reconcile
from tradeplat.execution.strategy_runner import CoreMomentumRunner, MomentumRunner, SpyTrendRunner
from tradeplat.ops import Context, main, run_worker
from tradeplat.strategy import MOMENTUM, SPY_TREND
from tradeplat.strategy.cash_sweep import CASH_SWEEP
from tradeplat.strategy.core_hold import CORE_HOLD

D = Decimal


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def broker(clock: Clock) -> FakeBroker:
    b = make_broker(clock)
    b.daily_bars["SPY"] = weekday_bars("SPY", TODAY, 25)  # average 600
    set_quote(b, "SPY", "604.00", "604.10", clock.now)  # above the band
    return b


@pytest.fixture
def ledger() -> InMemoryLedger:
    return InMemoryLedger()


def test_quiet_while_the_kill_switch_is_set(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    assert SpyTrendRunner().run_once(ledger, broker, clock=clock) == "kill_switch_set"
    assert ledger.of_type(AuditEventType.PROPOSAL_RECEIVED) == []


def test_quiet_when_reconciliation_is_stale(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    arm(ledger, clock)
    tick(clock, broker, 301)
    assert SpyTrendRunner().run_once(ledger, broker, clock=clock) == "reconciliation_stale"


def test_proposes_through_the_risk_engine_and_is_audited(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    arm(ledger, clock)
    result = SpyTrendRunner().run_once(ledger, broker, clock=clock)
    assert isinstance(result, PipelineResult)
    assert result.outcome == "submitted", result.decision.checks
    (received,) = ledger.of_type(AuditEventType.PROPOSAL_RECEIVED)
    assert received.actor == SPY_TREND
    assert received.payload["side"] == "buy"
    assert received.payload["quantity"] == "2"
    assert "entry" in str(received.payload["rationale"])
    assert ledger.of_type(AuditEventType.RISK_DECIDED)
    assert ledger.of_type(AuditEventType.ORDER_SUBMITTED)
    # The order is open now, so the next minute does nothing.
    assert SpyTrendRunner().run_once(ledger, broker, clock=clock) == "hold"


def test_data_failure_is_a_skip(ledger: InMemoryLedger, broker: FakeBroker, clock: Clock) -> None:
    arm(ledger, clock)
    broker.fail_next["get_daily_bars"] = BrokerUnavailable("timeout")
    assert SpyTrendRunner().run_once(ledger, broker, clock=clock) == "data_unavailable"
    assert ledger.of_type(AuditEventType.PROPOSAL_RECEIVED) == []


def test_market_closed_is_a_hold(ledger: InMemoryLedger, broker: FakeBroker, clock: Clock) -> None:
    arm(ledger, clock)
    broker.sessions.clear()
    assert SpyTrendRunner().run_once(ledger, broker, clock=clock) == "hold"


def test_rejection_starts_a_cooldown(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    arm(ledger, clock)
    # Previous close far away: the risk engine's previous-close band rejects.
    q = broker.quotes["SPY"]
    broker.quotes["SPY"] = q.model_copy(update={"previous_close": D("500")})
    runner = SpyTrendRunner()
    result = runner.run_once(ledger, broker, clock=clock)
    assert isinstance(result, PipelineResult)
    assert result.outcome == "rejected"
    tick(clock, broker, 60)
    arm(ledger, clock)  # keep reconciliation fresh
    assert runner.run_once(ledger, broker, clock=clock) == "cooldown"
    tick(clock, broker, 15 * 60)
    arm(ledger, clock)
    assert isinstance(runner.run_once(ledger, broker, clock=clock), PipelineResult)


# ---------- worker ----------


def ctx_for(ledger: InMemoryLedger, broker: FakeBroker, clock: Clock, answer: str) -> Context:
    def sleep(_s: float) -> None:
        tick(clock, broker, 60)

    return Context(
        ledger=ledger,
        broker=broker,
        clock=clock,
        out=io.StringIO(),
        sleep=sleep,
        inp=io.StringIO(answer),
    )


def test_worker_armed_at_the_prompt_trades_a_full_round_trip(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    ctx = ctx_for(ledger, broker, clock, "yes\n")
    run_worker(ctx, interval=60, iterations=1, strategy=SpyTrendRunner(), ask_to_arm=True)
    out = ctx.out.getvalue()  # type: ignore[attr-defined]
    assert "Type yes" in out
    assert "ARMED" in out
    assert "proposal SUBMITTED" in out
    status = read_status(ledger)
    assert not status.is_set
    assert (status.actor, status.reason) == ("operator", "armed at the worker prompt")

    (buy,) = [o for o in broker.get_broker_snapshot().orders if o.side is Side.BUY]
    broker.fill(buy.client_order_id, buy.quantity, D("604.10"))

    # Price falls through the lower band: the worker sells the whole position.
    set_quote(broker, "SPY", "596.90", "597.00", clock.now)
    run_worker(ctx, interval=60, iterations=2, strategy=SpyTrendRunner())
    # A restart sets the switch again, so nothing trades until re-armed.
    assert read_status(ledger).is_set
    assert not [o for o in broker.get_broker_snapshot().orders if o.side is Side.SELL]

    ctx.inp = io.StringIO("yes\n")
    run_worker(ctx, interval=60, iterations=1, strategy=SpyTrendRunner(), ask_to_arm=True)
    (sell,) = [o for o in broker.get_broker_snapshot().orders if o.side is Side.SELL]
    assert sell.quantity == buy.quantity
    assert sell.limit_price == D("596.90")


def test_worker_not_armed_without_yes(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    ctx = ctx_for(ledger, broker, clock, "no\n")
    run_worker(ctx, interval=60, iterations=2, strategy=SpyTrendRunner(), ask_to_arm=True)
    out = ctx.out.getvalue()  # type: ignore[attr-defined]
    assert "not armed" in out
    assert "trading off" in out
    assert read_status(ledger).is_set
    assert ledger.of_type(AuditEventType.PROPOSAL_RECEIVED) == []


def test_worker_asks_only_once(ledger: InMemoryLedger, broker: FakeBroker, clock: Clock) -> None:
    ctx = ctx_for(ledger, broker, clock, "")  # end of input: treated as "no"
    run_worker(ctx, interval=60, iterations=3, ask_to_arm=True)
    assert ctx.out.getvalue().count("Type yes") == 1  # type: ignore[attr-defined]


def test_worker_reports_a_tripped_kill_switch(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    ctx = ctx_for(ledger, broker, clock, "yes\n")
    calls = {"n": 0}
    original = ctx.sleep

    def sleep(s: float) -> None:
        calls["n"] += 1
        original(s)
        if calls["n"] == 1:
            set_kill_switch(ledger, broker, actor="risk_engine", reason="daily loss", now=clock())

    ctx.sleep = sleep
    run_worker(ctx, interval=60, iterations=2, strategy=SpyTrendRunner(), ask_to_arm=True)
    out = ctx.out.getvalue()  # type: ignore[attr-defined]
    assert "KILL SWITCH SET by risk_engine: daily loss" in out


def test_cli_run_with_strategy_and_prompt(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    ctx = ctx_for(ledger, broker, clock, "yes\n")
    code = main(
        ["run", "--strategy", "spy_trend", "--ask-to-arm", "--iterations", "1"], lambda: ctx
    )
    assert code == 0
    assert "proposal SUBMITTED" in ctx.out.getvalue()  # type: ignore[attr-defined]


def test_cli_rejects_unknown_strategy(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    with pytest.raises(SystemExit):
        main(["run", "--strategy", "yolo"], lambda: ctx_for(ledger, broker, clock, ""))


# ---------- momentum runner ----------


def _momentum_market(broker: FakeBroker, clock: Clock) -> None:
    """11:00 ET with rising AAPL and MSFT (MSFT stronger) and flat others."""
    clock.now = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)
    open_at = broker.sessions[TODAY].open_at
    for sym, closes in (("AAPL", rising()), ("MSFT", rising(start="400", step="1"))):
        broker.intraday_bars[sym] = five_minute_bars(sym, open_at, closes)
        last = D(closes[-1])
        set_quote(broker, sym, str(last - D("0.01")), str(last + D("0.01")), clock.now)


def test_momentum_runner_buys_the_strongest_through_the_pipeline(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    _momentum_market(broker, clock)
    arm(ledger, clock)
    result = MomentumRunner().run_once(ledger, broker, clock=clock)
    assert isinstance(result, PipelineResult)
    assert result.outcome == "submitted", result.decision.checks
    (received,) = ledger.of_type(AuditEventType.PROPOSAL_RECEIVED)
    assert received.actor == MOMENTUM
    assert received.payload["symbol"] == "MSFT"


def test_momentum_runner_pauses_only_the_rejected_symbol(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    _momentum_market(broker, clock)
    arm(ledger, clock)
    msft = broker.quotes["MSFT"]
    broker.quotes["MSFT"] = msft.model_copy(update={"previous_close": D("300")})  # band reject
    runner = MomentumRunner()
    first = runner.run_once(ledger, broker, clock=clock)
    assert isinstance(first, PipelineResult)
    assert first.outcome == "rejected"
    tick(clock, broker, 61)
    arm(ledger, clock)
    second = runner.run_once(ledger, broker, clock=clock)
    assert isinstance(second, PipelineResult)
    assert second.outcome == "submitted"
    assert second.decision.proposal_id != first.decision.proposal_id
    assert [o.symbol for o in broker.get_broker_snapshot().orders] == ["AAPL"]


def test_momentum_runner_survives_one_missing_quote(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    _momentum_market(broker, clock)
    arm(ledger, clock)
    broker.fail_next["get_quote"] = BrokerUnavailable("timeout")  # first symbol read: AAPL
    result = MomentumRunner().run_once(ledger, broker, clock=clock)
    assert isinstance(result, PipelineResult)
    assert result.outcome == "submitted"


def test_momentum_runner_holds_when_market_closed(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    arm(ledger, clock)
    broker.sessions.clear()
    assert MomentumRunner().run_once(ledger, broker, clock=clock) == "hold"


def test_cli_offers_both_strategies(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    _momentum_market(broker, clock)
    ctx = ctx_for(ledger, broker, clock, "yes\n")
    code = main(["run", "--strategy", "momentum", "--ask-to-arm", "--iterations", "1"], lambda: ctx)
    assert code == 0
    assert "proposal SUBMITTED" in ctx.out.getvalue()  # type: ignore[attr-defined]


# ---------- core + momentum runner (D-055) ----------


def _core_quotes(broker: FakeBroker, clock: Clock) -> None:
    for sym, mid in (("SPY", "600"), ("QQQ", "500"), ("DIA", "450"), ("IWM", "230")):
        set_quote(broker, sym, str(D(mid) - D("0.01")), str(D(mid) + D("0.01")), clock.now)


def test_core_momentum_builds_the_core_first_through_the_pipeline(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    _momentum_market(broker, clock)
    _core_quotes(broker, clock)
    arm(ledger, clock)
    result = CoreMomentumRunner().run_once(ledger, broker, clock=clock)
    assert isinstance(result, PipelineResult)
    assert result.outcome == "submitted", result.decision.checks
    (received,) = ledger.of_type(AuditEventType.PROPOSAL_RECEIVED)
    assert received.actor == CORE_HOLD
    assert received.payload["symbol"] in {"SPY", "QQQ", "DIA", "IWM"}


def test_core_momentum_trades_momentum_once_the_core_is_built(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    _momentum_market(broker, clock)
    _core_quotes(broker, clock)
    arm(ledger, clock)
    runner = CoreMomentumRunner()
    actors: list[str] = []
    for _ in range(20):
        result = runner.run_once(ledger, broker, clock=clock)
        assert isinstance(result, PipelineResult), result
        assert result.outcome == "submitted", result.decision.checks
        actors.append(ledger.of_type(AuditEventType.PROPOSAL_RECEIVED)[-1].actor)
        last = broker.get_broker_snapshot().orders[-1]
        broker.fill(last.client_order_id, last.quantity, last.limit_price)
        if actors[-1] == MOMENTUM:
            break
        tick(clock, broker, 61)
        arm(ledger, clock)
    assert actors[-1] == MOMENTUM
    assert set(actors[:-1]) == {CORE_HOLD}
    assert len(actors) - 1 >= 10  # about $50k at no more than $4.5k a time
    core = {p.symbol for p in broker.get_broker_snapshot().positions} - {"AAPL", "MSFT"}
    assert core == {"SPY", "QQQ", "DIA", "IWM"}
    assert broker.get_account().long_market_value >= D("47000")


def test_core_momentum_parks_spare_cash_in_sgov_within_limits(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    """D-057: after the core and momentum, spare cash goes to SGOV, inside every cap."""
    _momentum_market(broker, clock)
    _core_quotes(broker, clock)
    set_quote(broker, "SGOV", "100.49", "100.51", clock.now)
    arm(ledger, clock)
    runner = CoreMomentumRunner()
    actors: list[str] = []
    for _ in range(40):
        result = runner.run_once(ledger, broker, clock=clock)
        tick(clock, broker, 61)
        arm(ledger, clock)
        if result == "hold":
            continue
        assert isinstance(result, PipelineResult), result
        assert result.outcome == "submitted", result.decision.checks
        actors.append(ledger.of_type(AuditEventType.PROPOSAL_RECEIVED)[-1].actor)
        last = broker.get_broker_snapshot().orders[-1]
        broker.fill(last.client_order_id, last.quantity, last.limit_price)
    assert CASH_SWEEP in actors
    assert actors.index(CASH_SWEEP) > actors.index(MOMENTUM)  # sweep parks what is left
    account = broker.get_account()
    sgov = broker.get_broker_snapshot().position_quantity("SGOV") * D("100.50")
    assert D("20000") < sgov <= D("33250")
    assert account.long_market_value <= account.equity * D("0.85")  # reserve kept free


def test_momentum_position_is_carried_overnight_and_exits_next_morning(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    """D-056: no sale at the close; the next day's worker start re-arms on a passing
    reconciliation that includes the carried position, and the strategy can exit it."""
    _momentum_market(broker, clock)
    ctx = ctx_for(ledger, broker, clock, "yes\n")
    run_worker(ctx, interval=60, iterations=1, strategy=MomentumRunner(), ask_to_arm=True)
    (buy,) = broker.get_broker_snapshot().orders
    assert buy.symbol == "MSFT"
    broker.fill(buy.client_order_id, buy.quantity, buy.limit_price)

    # 15:50 ET: still rising, nothing is sold before the close.
    clock.now = datetime(2026, 12, 9, 20, 50, tzinfo=UTC)
    for s in ("AAPL", "MSFT"):
        set_quote(broker, s, str(broker.quotes[s].bid), str(broker.quotes[s].ask), clock.now)
    assert reconcile(ledger, broker, clock=clock).status == "passed"
    assert MomentumRunner().run_once(ledger, broker, clock=clock) == "hold"
    assert broker.get_broker_snapshot().position_quantity("MSFT") == buy.quantity

    # Next morning, 09:45 ET: the market opened 3% lower.
    broker.expire_open_orders()
    day2 = TODAY + timedelta(days=1)
    clock.now = datetime(2026, 12, 10, 14, 45, tzinfo=UTC)
    broker.sessions[day2] = MarketSession(
        session_date=day2,
        open_at=datetime(2026, 12, 10, 14, 30, tzinfo=UTC),
        close_at=datetime(2026, 12, 10, 21, 0, tzinfo=UTC),
        fetched_at=clock.now,
    )
    broker.intraday_bars["MSFT"] += five_minute_bars(
        "MSFT", broker.sessions[day2].open_at, ["404.00", "403.50", "403.00"]
    )
    set_quote(broker, "MSFT", "402.99", "403.01", clock.now)
    broker.quotes.pop("AAPL")
    ctx.inp = io.StringIO("yes\n")
    run_worker(ctx, interval=60, iterations=1, strategy=MomentumRunner(), ask_to_arm=True)
    out = ctx.out.getvalue()  # type: ignore[attr-defined]
    assert "ARMED" in out.split("Type yes")[-1]
    sells = [o for o in broker.get_broker_snapshot().orders if o.side is Side.SELL]
    assert [(o.symbol, o.quantity) for o in sells] == [("MSFT", buy.quantity)]
