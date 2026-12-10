"""Phase 4: reconciliation. Broker is the source of truth; any mismatch sets the kill switch."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest

from tests.harness import TODAY, Clock, arm, make_broker, proposal, set_quote, tick
from tradeplat.brokers import BrokerUnavailable
from tradeplat.brokers.fake import FakeBroker
from tradeplat.domain import AuditEventType, OrderRequest, OrderStatus, Side
from tradeplat.execution.kill_switch import clear_kill_switch, read_status
from tradeplat.execution.ledger import InMemoryLedger
from tradeplat.execution.pipeline import handle_proposal
from tradeplat.execution.reconcile import reconcile
from tradeplat.execution.state import build_risk_state
from tradeplat.risk.limits import PAPER_LIMITS
from tradeplat.strategy.universe import MOMENTUM_WATCHLIST

D = Decimal


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def broker(clock: Clock) -> FakeBroker:
    return make_broker(clock)


@pytest.fixture
def ledger(clock: Clock, broker: FakeBroker) -> InMemoryLedger:
    """Armed, with a first (baseline) reconciliation already passed."""
    led = InMemoryLedger()
    arm(led, clock)
    assert reconcile(led, broker, clock=clock).status == "passed"
    return led


def _buy(ledger: InMemoryLedger, broker: FakeBroker, clock: Clock, **kw: str) -> str:
    tick(clock, broker, 61)
    reconcile(ledger, broker, clock=clock)
    p = proposal(clock, **kw)  # type: ignore[arg-type]
    assert handle_proposal(ledger, broker, p, clock=clock).outcome == "submitted"
    return str(p.proposal_id)


def _sell(
    ledger: InMemoryLedger,
    broker: FakeBroker,
    clock: Clock,
    qty: str,
    price: str,
    symbol: str = "AAPL",
) -> str:
    tick(clock, broker, 61)
    reconcile(ledger, broker, clock=clock)
    p = proposal(clock, side=Side.SELL, qty=qty, price=price, symbol=symbol)
    assert handle_proposal(ledger, broker, p, clock=clock).outcome == "submitted"
    return str(p.proposal_id)


def _mismatch(ledger: InMemoryLedger) -> list[str]:
    events = ledger.of_type(AuditEventType.RECONCILIATION_MISMATCH)
    issues = events[-1].payload["issues"]
    assert isinstance(issues, list)
    return [str(i) for i in issues]


def test_first_run_takes_a_baseline_and_marks_equity(clock: Clock, broker: FakeBroker) -> None:
    ledger = InMemoryLedger()
    broker.positions["MSFT"] = (D("3"), D("390"))  # pre-existing holding is accepted
    broker.previous_close_equity = D("99000")
    assert reconcile(ledger, broker, clock=clock).status == "passed"
    passed = ledger.of_type(AuditEventType.RECONCILIATION_PASSED)[-1].payload
    assert passed["baseline"] is True
    marks = ledger.of_type(AuditEventType.EQUITY_MARKED)
    assert [m.payload for m in marks] == [
        {"session_date": TODAY.isoformat(), "previous_close_equity": "99000"}
    ]
    # One mark per day.
    reconcile(ledger, broker, clock=clock)
    assert len(ledger.of_type(AuditEventType.EQUITY_MARKED)) == 1
    assert build_risk_state(ledger, now=clock.now).start_of_day_equity == D("99000")


def test_no_previous_close_equity_means_no_mark(clock: Clock, broker: FakeBroker) -> None:
    ledger = InMemoryLedger()
    broker.previous_close_equity = None
    reconcile(ledger, broker, clock=clock)
    assert ledger.of_type(AuditEventType.EQUITY_MARKED) == []


def test_fills_of_our_orders_pass_and_are_recorded(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    cid = _buy(ledger, broker, clock)
    assert reconcile(ledger, broker, clock=clock).status == "passed"
    broker.fill(cid, D("4"), D("187.25"))
    assert reconcile(ledger, broker, clock=clock).status == "passed"
    broker.fill(cid, D("6"), D("187.25"))
    assert reconcile(ledger, broker, clock=clock).status == "passed"
    updates = [
        e.payload
        for e in ledger.of_type(AuditEventType.ORDER_UPDATED)
        if str(e.correlation_id) == cid
    ]
    assert [u["status"] for u in updates] == ["accepted", "partially_filled", "filled"]
    assert updates[-1]["filled_quantity"] == "10"
    assert not read_status(ledger).is_set


def test_unchanged_orders_are_not_re_recorded(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    _buy(ledger, broker, clock)
    reconcile(ledger, broker, clock=clock)
    n = len(ledger.of_type(AuditEventType.ORDER_UPDATED))
    reconcile(ledger, broker, clock=clock)
    assert len(ledger.of_type(AuditEventType.ORDER_UPDATED)) == n


def test_unknown_order_at_broker_sets_the_kill_switch(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    rogue = uuid4()
    broker.submit_order(
        OrderRequest(
            client_order_id=str(rogue),
            proposal_id=rogue,
            symbol="AAPL",
            side=Side.BUY,
            quantity=D("1"),
            limit_price=D("187"),
        )
    )
    result = reconcile(ledger, broker, clock=clock)
    assert result.status == "mismatch"
    assert any("unknown order" in i for i in _mismatch(ledger))
    status = read_status(ledger)
    assert status.is_set
    assert status.actor == "reconciler"
    got = broker.get_order(str(rogue))
    assert got is not None
    assert got.status is OrderStatus.CANCELED  # set cancels open orders


def test_rejected_proposal_id_at_broker_is_unknown(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    p = proposal(clock, symbol="TSLA")
    assert handle_proposal(ledger, broker, p, clock=clock).outcome == "rejected"
    broker.submit_order(
        OrderRequest(
            client_order_id=str(p.proposal_id),
            proposal_id=p.proposal_id,
            symbol="AAPL",
            side=Side.BUY,
            quantity=D("1"),
            limit_price=D("187"),
        )
    )
    assert reconcile(ledger, broker, clock=clock).status == "mismatch"


def test_position_change_without_fills_is_a_mismatch(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    broker.positions["MSFT"] = (D("5"), D("400"))  # appeared from nowhere
    assert reconcile(ledger, broker, clock=clock).status == "mismatch"
    assert any("MSFT" in i for i in _mismatch(ledger))
    assert read_status(ledger).is_set


def test_short_position_is_a_mismatch(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    broker.positions["AAPL"] = (D("-1"), D("187"))
    assert reconcile(ledger, broker, clock=clock).status == "mismatch"
    assert any("short" in i for i in _mismatch(ledger))


def test_tracked_order_missing_at_broker_is_a_mismatch(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    cid = _buy(ledger, broker, clock)
    reconcile(ledger, broker, clock=clock)
    del broker._orders[cid]  # the broker forgot it
    assert reconcile(ledger, broker, clock=clock).status == "mismatch"
    assert any(cid in i for i in _mismatch(ledger))


def test_yesterdays_order_that_left_the_snapshot_is_looked_up(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    cid = _buy(ledger, broker, clock)
    reconcile(ledger, broker, clock=clock)  # open at this pass
    broker.fill(cid, D("10"), D("187.25"))
    tick(clock, broker, 24 * 3600)  # next day: the filled order drops out of the snapshot
    assert reconcile(ledger, broker, clock=clock).status == "passed"


def test_a_fill_between_reads_is_absorbed_by_the_retry(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    cid = _buy(ledger, broker, clock)
    reconcile(ledger, broker, clock=clock)
    original = broker.get_order
    calls = {"n": 0}

    def racing_get_order(client_order_id: str):  # type: ignore[no-untyped-def]
        # First read: the position already includes the fill, the order does not yet.
        calls["n"] += 1
        got = original(client_order_id)
        if calls["n"] == 1 and got is not None:
            return got.model_copy(update={"filled_quantity": D("0"), "average_fill_price": None})
        return got

    broker.fill(cid, D("10"), D("187.25"))
    broker.get_order = racing_get_order  # type: ignore[method-assign]
    assert reconcile(ledger, broker, clock=clock).status == "passed"


def test_broker_outage_is_unavailable_not_mismatch(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    broker.fail_next["get_broker_snapshot"] = BrokerUnavailable("down")
    assert reconcile(ledger, broker, clock=clock).status == "unavailable"
    assert not read_status(ledger).is_set


def test_round_trips_are_recorded_with_realised_pnl(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    buy = _buy(ledger, broker, clock)
    broker.fill(buy, D("10"), D("187.25"))
    reconcile(ledger, broker, clock=clock)
    # Partial exit at a profit, then the rest at a loss: one round trip, net P&L.
    s1 = _sell(ledger, broker, clock, "4", "187.25")
    broker.fill(s1, D("4"), D("188.25"))  # +4
    reconcile(ledger, broker, clock=clock)
    assert ledger.of_type(AuditEventType.ROUND_TRIP_CLOSED) == []
    s2 = _sell(ledger, broker, clock, "6", "187.25")
    broker.fill(s2, D("6"), D("186.25"))  # -6
    result = reconcile(ledger, broker, clock=clock)
    assert result.status == "passed"
    trips = ledger.of_type(AuditEventType.ROUND_TRIP_CLOSED)
    assert [t.payload for t in trips] == [{"symbol": "AAPL", "pnl": "-2.00"}]
    assert build_risk_state(ledger, now=clock.now).consecutive_losing_round_trips == 1


def test_losing_streak_limit_trips_the_kill_switch(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    n = PAPER_LIMITS.max_consecutive_losing_round_trips
    # Rotate symbols so no per-symbol buy cap gets in the way.
    symbols = sorted(MOMENTUM_WATCHLIST)[:n]
    assert len(symbols) == n
    for symbol in symbols:
        set_quote(broker, symbol, "99.95", "100.05", clock.now)
    for symbol in symbols:
        buy = _buy(ledger, broker, clock, qty="1", price="100", symbol=symbol)
        broker.fill(buy, D("1"), D("100"))
        sell = _sell(ledger, broker, clock, "1", "100", symbol=symbol)
        broker.fill(sell, D("1"), D("99.90"))
    reconcile(ledger, broker, clock=clock)
    assert build_risk_state(ledger, now=clock.now).consecutive_losing_round_trips == n
    tick(clock, broker, 61)
    result = handle_proposal(ledger, broker, proposal(clock, qty="1", price="100"), clock=clock)
    assert result.outcome == "rejected"
    assert any(r.startswith("losing_streak_limit") for r in result.kill_switch_reasons)
    assert read_status(ledger).is_set


def test_pass_while_set_cancels_open_orders(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    cid = _buy(ledger, broker, clock)
    from tradeplat.execution.kill_switch import set_kill_switch

    broker.fail_next["cancel_all_orders"] = BrokerUnavailable("down")
    set_kill_switch(ledger, broker, actor="operator", reason="pause", now=clock.now)
    got = broker.get_order(cid)
    assert got is not None
    assert got.status is OrderStatus.ACCEPTED  # the cancel failed
    assert reconcile(ledger, broker, clock=clock).status == "passed"
    got = broker.get_order(cid)
    assert got is not None
    assert got.status is OrderStatus.CANCELED


def test_operator_rebaseline_after_a_mismatch_allows_clear(
    ledger: InMemoryLedger, broker: FakeBroker, clock: Clock
) -> None:
    broker.positions["MSFT"] = (D("5"), D("400"))
    assert reconcile(ledger, broker, clock=clock).status == "mismatch"
    assert reconcile(ledger, broker, clock=clock).status == "mismatch"  # still
    with pytest.raises(ValueError, match="operator"):
        reconcile(ledger, broker, clock=clock, rebaseline_by="reconciler")
    assert reconcile(ledger, broker, clock=clock, rebaseline_by="operator").status == "passed"
    passed = [
        r.event
        for r in ledger.records
        if r.event.event_type is AuditEventType.RECONCILIATION_PASSED
    ]
    assert passed[-1].actor == "operator"
    assert passed[-1].payload["baseline"] is True
    clear_kill_switch(ledger, actor="operator", reason="investigated", now=clock.now)
    assert reconcile(ledger, broker, clock=clock).status == "passed"
