"""P5-2: the strategy runner and the worker that drives it.

The runner only proposes through the pipeline, stays quiet while the switch is
set or reconciliation is stale, and the worker can be armed by a human at its prompt.
"""

from __future__ import annotations

import io
from decimal import Decimal

import pytest

from tests.harness import TODAY, Clock, arm, make_broker, set_quote, tick
from tests.strategy_helpers import weekday_bars
from tradeplat.brokers.base import BrokerUnavailable
from tradeplat.brokers.fake import FakeBroker
from tradeplat.domain import AuditEventType, Side
from tradeplat.execution.kill_switch import read_status, set_kill_switch
from tradeplat.execution.ledger import InMemoryLedger
from tradeplat.execution.pipeline import PipelineResult
from tradeplat.execution.strategy_runner import StrategyRunner
from tradeplat.ops import Context, main, run_worker
from tradeplat.strategy import SPY_TREND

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
    assert StrategyRunner().run_once(ledger, broker, clock=clock) == "kill_switch_set"
    assert ledger.of_type(AuditEventType.PROPOSAL_RECEIVED) == []


def test_quiet_when_reconciliation_is_stale(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    arm(ledger, clock)
    tick(clock, broker, 301)
    assert StrategyRunner().run_once(ledger, broker, clock=clock) == "reconciliation_stale"


def test_proposes_through_the_risk_engine_and_is_audited(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    arm(ledger, clock)
    result = StrategyRunner().run_once(ledger, broker, clock=clock)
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
    assert StrategyRunner().run_once(ledger, broker, clock=clock) == "hold"


def test_data_failure_is_a_skip(ledger: InMemoryLedger, broker: FakeBroker, clock: Clock) -> None:
    arm(ledger, clock)
    broker.fail_next["get_daily_bars"] = BrokerUnavailable("timeout")
    assert StrategyRunner().run_once(ledger, broker, clock=clock) == "data_unavailable"
    assert ledger.of_type(AuditEventType.PROPOSAL_RECEIVED) == []


def test_market_closed_is_a_hold(ledger: InMemoryLedger, broker: FakeBroker, clock: Clock) -> None:
    arm(ledger, clock)
    broker.sessions.clear()
    assert StrategyRunner().run_once(ledger, broker, clock=clock) == "hold"


def test_rejection_starts_a_cooldown(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    arm(ledger, clock)
    # Previous close far away: the risk engine's previous-close band rejects.
    q = broker.quotes["SPY"]
    broker.quotes["SPY"] = q.model_copy(update={"previous_close": D("500")})
    runner = StrategyRunner()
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
    run_worker(ctx, interval=60, iterations=1, strategy=StrategyRunner(), ask_to_arm=True)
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
    run_worker(ctx, interval=60, iterations=2, strategy=StrategyRunner())
    # A restart sets the switch again, so nothing trades until re-armed.
    assert read_status(ledger).is_set
    assert not [o for o in broker.get_broker_snapshot().orders if o.side is Side.SELL]

    ctx.inp = io.StringIO("yes\n")
    run_worker(ctx, interval=60, iterations=1, strategy=StrategyRunner(), ask_to_arm=True)
    (sell,) = [o for o in broker.get_broker_snapshot().orders if o.side is Side.SELL]
    assert sell.quantity == buy.quantity
    assert sell.limit_price == D("596.90")


def test_worker_not_armed_without_yes(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    ctx = ctx_for(ledger, broker, clock, "no\n")
    run_worker(ctx, interval=60, iterations=2, strategy=StrategyRunner(), ask_to_arm=True)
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
    run_worker(ctx, interval=60, iterations=2, strategy=StrategyRunner(), ask_to_arm=True)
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
