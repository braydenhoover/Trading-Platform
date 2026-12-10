"""Phase 4: the order pipeline (proposal -> risk -> broker -> audit)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from tests.harness import (
    TODAY,
    Clock,
    arm,
    make_broker,
    mark_equity,
    pass_reconciliation,
    proposal,
    set_quote,
    tick,
)
from tradeplat.brokers import BrokerError, BrokerUnavailable, OrderRejected
from tradeplat.brokers.fake import FakeBroker
from tradeplat.domain import AuditEvent, AuditEventType, OrderStatus, Side
from tradeplat.execution.kill_switch import clear_kill_switch, read_status
from tradeplat.execution.ledger import InMemoryLedger
from tradeplat.execution.pipeline import DuplicateProposal, handle_proposal
from tradeplat.execution.records import RoundTripClosed
from tradeplat.execution.state import build_risk_state

D = Decimal


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def broker(clock: Clock) -> FakeBroker:
    return make_broker(clock)


@pytest.fixture
def ledger(clock: Clock) -> InMemoryLedger:
    led = InMemoryLedger()
    arm(led, clock)
    return led


def _types(ledger: InMemoryLedger, correlation_id: object) -> list[AuditEventType]:
    return [r.event.event_type for r in ledger.records if r.event.correlation_id == correlation_id]


def test_approved_proposal_is_submitted_and_fully_audited(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    p = proposal(clock)
    result = handle_proposal(ledger, broker, p, clock=clock)
    assert result.outcome == "submitted"
    assert result.decision.approved
    assert result.update is not None
    assert result.update.status is OrderStatus.ACCEPTED
    assert broker.get_order(str(p.proposal_id)) is not None
    story = [r.event for r in ledger.records if r.event.correlation_id == p.proposal_id]
    assert [e.event_type for e in story] == [
        AuditEventType.PROPOSAL_RECEIVED,
        AuditEventType.RISK_DECIDED,
        AuditEventType.ORDER_SUBMITTED,
    ]
    assert [e.actor for e in story] == ["operator", "risk_engine", "broker:fake"]
    decided = story[1].payload
    assert decided["kill_switch_reasons"] == []
    assert isinstance(decided["decision"], dict)
    assert decided["decision"]["approved"] is True
    sent = story[2].payload
    assert isinstance(sent["request"], dict)
    assert sent["request"]["limit_price"] == "187.25"
    assert sent["found_by_lookup"] is False


def test_kill_switch_set_by_default_rejects(broker: FakeBroker, clock: Clock) -> None:
    ledger = InMemoryLedger()  # never armed
    p = proposal(clock)
    result = handle_proposal(ledger, broker, p, clock=clock)
    assert result.outcome == "rejected"
    failed = [c.name for c in result.decision.checks if not c.passed]
    assert "kill_switch_clear" in failed
    assert broker.get_order(str(p.proposal_id)) is None
    assert AuditEventType.ORDER_SUBMITTED not in _types(ledger, p.proposal_id)


def test_rejected_proposal_is_audited_and_not_sent(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    p = proposal(clock)
    otc = broker.get_asset(p.symbol).model_copy(update={"exchange": "OTC"})
    broker.assets[p.symbol] = otc  # not a major exchange
    result = handle_proposal(ledger, broker, p, clock=clock)
    assert result.outcome == "rejected"
    assert _types(ledger, p.proposal_id) == [
        AuditEventType.PROPOSAL_RECEIVED,
        AuditEventType.RISK_DECIDED,
    ]
    assert broker.get_order(str(p.proposal_id)) is None


def test_a_proposal_is_judged_once(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    p = proposal(clock)
    handle_proposal(ledger, broker, p, clock=clock)
    with pytest.raises(DuplicateProposal):
        handle_proposal(ledger, broker, p, clock=clock)


@pytest.mark.parametrize(
    ("method", "check"),
    [
        ("get_account", "account_fresh"),
        ("get_broker_snapshot", "positions_fresh"),
        ("get_quote", "quote_fresh"),
        ("get_session", "calendar_current"),
    ],
)
def test_failed_broker_read_fails_closed(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock, method: str, check: str
) -> None:
    broker.fail_next[method] = BrokerUnavailable("timeout")
    result = handle_proposal(ledger, broker, proposal(clock), clock=clock)
    assert result.outcome == "rejected"
    by_name = {c.name: c for c in result.decision.checks}
    assert not by_name[check].passed
    assert "missing input" in by_name[check].detail


def test_market_closed_day_rejects(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    broker.sessions.clear()
    result = handle_proposal(ledger, broker, proposal(clock), clock=clock)
    assert result.outcome == "rejected"


def test_stale_reconciliation_rejects(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    tick(clock, broker, 360)
    result = handle_proposal(ledger, broker, proposal(clock), clock=clock)
    assert result.outcome == "rejected"
    by_name = {c.name: c for c in result.decision.checks}
    assert not by_name["reconciliation_fresh"].passed


def test_loss_limit_sets_the_kill_switch_and_cancels_orders(
    broker: FakeBroker, clock: Clock
) -> None:
    ledger = InMemoryLedger()
    arm(ledger, clock)
    resting = proposal(clock, price="187.00")
    assert handle_proposal(ledger, broker, resting, clock=clock).outcome == "submitted"
    # Yesterday's close was far higher: today's equity is past the daily loss limit.
    mark_equity(ledger, TODAY, "110000", clock.now)
    tick(clock, broker, 61)  # clear of the duplicate guard
    pass_reconciliation(ledger, clock.now)
    result = handle_proposal(ledger, broker, proposal(clock), clock=clock)
    assert result.outcome == "rejected"
    assert any(r.startswith("daily_loss_limit") for r in result.kill_switch_reasons)
    status = read_status(ledger)
    assert status.is_set
    assert status.actor == "risk_engine"
    assert "daily_loss_limit" in status.reason
    got = broker.get_order(str(resting.proposal_id))
    assert got is not None
    assert got.status is OrderStatus.CANCELED


def test_lost_submit_response_is_found_by_lookup(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    broker.lose_next_submit_response = BrokerUnavailable("read timeout")
    p = proposal(clock)
    result = handle_proposal(ledger, broker, p, clock=clock)
    assert result.outcome == "submitted"
    sent = ledger.of_type(AuditEventType.ORDER_SUBMITTED)[-1]
    assert sent.payload["found_by_lookup"] is True
    assert ledger.of_type(AuditEventType.ORDER_SUBMIT_FAILED) == []


def _fail(ledger: InMemoryLedger, broker: FakeBroker, clock: Clock, err: BrokerError) -> str:
    broker.fail_next["submit_order"] = err
    tick(clock, broker, 1)
    result = handle_proposal(ledger, broker, proposal(clock), clock=clock)
    return result.outcome


def test_refused_order_is_audited_as_failed(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    assert _fail(ledger, broker, clock, OrderRejected("no", code="40310000")) == "failed"
    failed = ledger.of_type(AuditEventType.ORDER_SUBMIT_FAILED)[-1]
    assert failed.payload["outcome"] == "refused"
    assert failed.payload["code"] == "40310000"


def test_unknown_outcome_when_lookup_fails_too(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    broker.fail_next["get_order"] = BrokerUnavailable("down")
    assert _fail(ledger, broker, clock, BrokerUnavailable("timeout")) == "failed"
    assert ledger.of_type(AuditEventType.ORDER_SUBMIT_FAILED)[-1].payload["outcome"] == "unknown"


def test_three_consecutive_submit_failures_set_the_kill_switch(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    for _ in range(2):
        assert _fail(ledger, broker, clock, BrokerUnavailable("timeout")) == "failed"
        assert not read_status(ledger).is_set
    assert _fail(ledger, broker, clock, BrokerUnavailable("timeout")) == "failed"
    status = read_status(ledger)
    assert status.is_set
    assert status.actor == "execution"
    assert "3 consecutive submit failures" in status.reason
    assert build_risk_state(ledger, now=clock.now).consecutive_submit_failures == 3
    # The operator's clear resets the counter.
    pass_reconciliation(ledger, clock.now)
    clear_kill_switch(ledger, actor="operator", reason="broker back", now=clock.now)
    assert build_risk_state(ledger, now=clock.now).consecutive_submit_failures == 0


def test_a_success_resets_the_failure_count(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    _fail(ledger, broker, clock, BrokerUnavailable("timeout"))
    _fail(ledger, broker, clock, BrokerUnavailable("timeout"))
    tick(clock, broker, 1)
    assert handle_proposal(ledger, broker, proposal(clock), clock=clock).outcome == "submitted"
    tick(clock, broker, 61)  # clear of the duplicate guard
    pass_reconciliation(ledger, clock.now)
    _fail(ledger, broker, clock, BrokerUnavailable("timeout"))
    assert not read_status(ledger).is_set
    assert build_risk_state(ledger, now=clock.now).consecutive_submit_failures == 1


# ---------- risk state from the ledger ----------


def test_equity_baselines_from_marks(clock: Clock) -> None:
    ledger = InMemoryLedger()
    mark_equity(ledger, date(2026, 12, 4), "120000", clock.now)  # previous week, the peak
    mark_equity(ledger, date(2026, 12, 7), "101000", clock.now)  # Monday: start of week
    mark_equity(ledger, date(2026, 12, 8), "102000", clock.now)
    mark_equity(ledger, TODAY, "100500", clock.now)
    state = build_risk_state(ledger, now=clock.now)
    assert state.start_of_day_equity == D("100500")
    assert state.start_of_week_equity == D("101000")
    assert state.peak_end_of_day_equity == D("120000")


def test_no_mark_today_means_missing_baseline(clock: Clock) -> None:
    ledger = InMemoryLedger()
    mark_equity(ledger, date(2026, 12, 8), "100000", clock.now)
    state = build_risk_state(ledger, now=clock.now)
    assert state.start_of_day_equity is None
    assert state.start_of_week_equity == D("100000")


def test_latest_mismatch_means_no_passing_reconciliation(clock: Clock) -> None:
    ledger = InMemoryLedger()
    pass_reconciliation(ledger, clock.now)
    assert build_risk_state(ledger, now=clock.now).last_reconciliation_passed_at == clock.now
    ledger.append(
        AuditEvent(
            event_type=AuditEventType.RECONCILIATION_MISMATCH,
            actor="reconciler",
            correlation_id=ledger.streams.reconciliation,
            occurred_at=clock.now,
            payload={},
        )
    )
    assert build_risk_state(ledger, now=clock.now).last_reconciliation_passed_at is None


def test_losing_streak_counts_trailing_losses_since_clear(
    ledger: InMemoryLedger, clock: Clock
) -> None:
    def trip(pnl: str) -> None:
        ledger.append(
            AuditEvent.of(
                event_type=AuditEventType.ROUND_TRIP_CLOSED,
                actor="reconciler",
                correlation_id=ledger.streams.round_trips,
                occurred_at=clock.now,
                subject=RoundTripClosed(symbol="AAPL", pnl=D(pnl)),
            )
        )

    trip("-1")
    trip("5")
    trip("-2")
    trip("-3")
    assert build_risk_state(ledger, now=clock.now).consecutive_losing_round_trips == 2
    trip("0")  # break-even is not a loss
    assert build_risk_state(ledger, now=clock.now).consecutive_losing_round_trips == 0


def test_end_to_end_buy_fill_then_sell(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    buy = proposal(clock)
    assert handle_proposal(ledger, broker, buy, clock=clock).outcome == "submitted"
    broker.fill(str(buy.proposal_id), D("10"), D("187.25"))
    tick(clock, broker, 1)
    sell = proposal(clock, side=Side.SELL, price="187.25")
    assert handle_proposal(ledger, broker, sell, clock=clock).outcome == "submitted"


def test_asset_read_failure_rejects_fail_closed(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    broker.fail_next["get_asset"] = BrokerUnavailable("assets endpoint down")
    p = proposal(clock)
    result = handle_proposal(ledger, broker, p, clock=clock)
    assert result.outcome == "rejected"
    failed = {c.name: c.detail for c in result.decision.checks if not c.passed}
    assert failed == {
        "asset_fresh": "missing input: asset metadata",
        "symbol_allowed": "missing input: asset metadata",
    }
    assert broker.get_order(str(p.proposal_id)) is None


def test_any_major_exchange_stock_is_tradable_without_a_list(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    set_quote(broker, "ZZZZ", "49.95", "50.05", clock.now)
    p = proposal(clock, symbol="ZZZZ", qty="1", price="50.05")
    result = handle_proposal(ledger, broker, p, clock=clock)
    assert result.outcome == "submitted", [
        (c.name, c.detail) for c in result.decision.checks if not c.passed
    ]
