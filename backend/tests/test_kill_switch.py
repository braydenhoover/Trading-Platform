"""Phase 4: kill switch state, set (cancels orders, never sells), operator-only clear."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from tradeplat.brokers import BrokerUnavailable
from tradeplat.brokers.fake import FakeBroker
from tradeplat.domain import AuditEvent, AuditEventType, OrderRequest, OrderStatus, Side
from tradeplat.domain.types import DomainModel
from tradeplat.execution.kill_switch import (
    KillSwitchError,
    clear_kill_switch,
    read_status,
    set_kill_switch,
)
from tradeplat.execution.ledger import InMemoryLedger

D = Decimal
NOW = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)


class _Empty(DomainModel):
    pass


@pytest.fixture
def ledger() -> InMemoryLedger:
    return InMemoryLedger()


@pytest.fixture
def broker() -> FakeBroker:
    b = FakeBroker(clock=lambda: NOW, cash=D("100000"))
    b.positions["AAPL"] = (D("10"), D("180"))
    return b


def _recon(ledger: InMemoryLedger, at: datetime, *, passed: bool = True) -> None:
    ledger.append(
        AuditEvent.of(
            event_type=AuditEventType.RECONCILIATION_PASSED
            if passed
            else AuditEventType.RECONCILIATION_MISMATCH,
            actor="reconciler",
            correlation_id=ledger.streams.reconciliation,
            occurred_at=at,
            subject=_Empty(),
        )
    )


def _armed(ledger: InMemoryLedger, broker: FakeBroker) -> None:
    set_kill_switch(ledger, broker, actor="operator", reason="startup", now=NOW)
    _recon(ledger, NOW)
    clear_kill_switch(ledger, actor="operator", reason="armed", now=NOW)


def test_no_record_means_set(ledger: InMemoryLedger) -> None:
    status = read_status(ledger)
    assert status.is_set
    assert status.record_id is None


def test_set_is_audited_with_actor_and_reason(ledger: InMemoryLedger, broker: FakeBroker) -> None:
    _armed(ledger, broker)
    assert not read_status(ledger).is_set
    set_kill_switch(ledger, broker, actor="reconciler", reason="position mismatch", now=NOW)
    status = read_status(ledger)
    assert status.is_set
    assert status.actor == "reconciler"
    assert status.reason == "position mismatch"
    sets = ledger.of_type(AuditEventType.KILL_SWITCH_SET)
    assert sets[-1].payload == {"reason": "position mismatch"}
    assert sets[-1].correlation_id == ledger.streams.kill_switch


def test_set_cancels_open_orders_and_leaves_positions(
    ledger: InMemoryLedger, broker: FakeBroker
) -> None:
    pid = UUID(int=1)
    broker.submit_order(
        OrderRequest(
            client_order_id=str(pid),
            proposal_id=pid,
            symbol="AAPL",
            side=Side.SELL,
            quantity=D("5"),
            limit_price=D("190"),
        )
    )
    set_kill_switch(ledger, broker, actor="operator", reason="test", now=NOW)
    got = broker.get_order(str(pid))
    assert got is not None
    assert got.status is OrderStatus.CANCELED
    assert broker.positions["AAPL"] == (D("10"), D("180"))  # never sells
    cancels = ledger.of_type(AuditEventType.KILL_SWITCH_ORDERS_CANCELED)
    assert cancels[-1].payload == {"outcome": "ok", "error": None}
    assert cancels[-1].actor == "broker:fake"


def test_set_survives_a_cancel_failure(ledger: InMemoryLedger, broker: FakeBroker) -> None:
    broker.fail_next["cancel_all_orders"] = BrokerUnavailable("timeout")
    set_kill_switch(ledger, broker, actor="operator", reason="test", now=NOW)
    assert read_status(ledger).is_set
    cancels = ledger.of_type(AuditEventType.KILL_SWITCH_ORDERS_CANCELED)
    assert cancels[-1].payload["outcome"] == "failed"
    # The set event is written before the cancel is attempted.
    types = [r.event.event_type for r in ledger.records]
    assert types.index(AuditEventType.KILL_SWITCH_SET) < types.index(
        AuditEventType.KILL_SWITCH_ORDERS_CANCELED
    )


def test_set_when_already_set_is_still_audited(ledger: InMemoryLedger, broker: FakeBroker) -> None:
    set_kill_switch(ledger, broker, actor="operator", reason="a", now=NOW)
    set_kill_switch(ledger, broker, actor="risk_engine", reason="b", now=NOW)
    assert len(ledger.of_type(AuditEventType.KILL_SWITCH_SET)) == 2
    assert read_status(ledger).reason == "b"


@pytest.mark.parametrize("actor", ["risk_engine", "reconciler", "strategy:x", "broker:fake"])
def test_only_the_operator_clears(ledger: InMemoryLedger, broker: FakeBroker, actor: str) -> None:
    set_kill_switch(ledger, broker, actor="operator", reason="x", now=NOW)
    _recon(ledger, NOW)
    with pytest.raises(KillSwitchError, match="only the operator"):
        clear_kill_switch(ledger, actor=actor, reason="go", now=NOW)
    assert read_status(ledger).is_set


def test_clear_needs_a_reason(ledger: InMemoryLedger, broker: FakeBroker) -> None:
    set_kill_switch(ledger, broker, actor="operator", reason="x", now=NOW)
    _recon(ledger, NOW)
    with pytest.raises(KillSwitchError, match="reason"):
        clear_kill_switch(ledger, actor="operator", reason="  ", now=NOW)


def test_clear_needs_a_reconciliation(ledger: InMemoryLedger, broker: FakeBroker) -> None:
    set_kill_switch(ledger, broker, actor="operator", reason="x", now=NOW)
    with pytest.raises(KillSwitchError, match="did not pass"):
        clear_kill_switch(ledger, actor="operator", reason="go", now=NOW)


def test_clear_refuses_after_a_mismatch(ledger: InMemoryLedger, broker: FakeBroker) -> None:
    set_kill_switch(ledger, broker, actor="operator", reason="x", now=NOW)
    _recon(ledger, NOW)
    _recon(ledger, NOW, passed=False)
    with pytest.raises(KillSwitchError, match="did not pass"):
        clear_kill_switch(ledger, actor="operator", reason="go", now=NOW)


def test_clear_needs_a_reconciliation_after_the_set(
    ledger: InMemoryLedger, broker: FakeBroker
) -> None:
    _recon(ledger, NOW)
    set_kill_switch(ledger, broker, actor="reconciler", reason="x", now=NOW)
    with pytest.raises(KillSwitchError, match="since the kill switch was set"):
        clear_kill_switch(ledger, actor="operator", reason="go", now=NOW)


def test_clear_needs_a_fresh_reconciliation(ledger: InMemoryLedger, broker: FakeBroker) -> None:
    set_kill_switch(ledger, broker, actor="operator", reason="x", now=NOW)
    _recon(ledger, NOW)
    later = NOW + timedelta(minutes=5, seconds=1)
    with pytest.raises(KillSwitchError, match="old"):
        clear_kill_switch(ledger, actor="operator", reason="go", now=later)
    clear_kill_switch(ledger, actor="operator", reason="go", now=NOW + timedelta(minutes=5))
    assert not read_status(ledger).is_set


def test_clear_when_not_set_is_refused(ledger: InMemoryLedger, broker: FakeBroker) -> None:
    _armed(ledger, broker)
    with pytest.raises(KillSwitchError, match="not set"):
        clear_kill_switch(ledger, actor="operator", reason="again", now=NOW)


def test_clear_is_audited(ledger: InMemoryLedger, broker: FakeBroker) -> None:
    _armed(ledger, broker)
    cleared = ledger.of_type(AuditEventType.KILL_SWITCH_CLEARED)
    assert len(cleared) == 1
    assert cleared[0].actor == "operator"
    assert cleared[0].payload == {"reason": "armed"}


def test_ledger_lock_is_reentrant(ledger: InMemoryLedger) -> None:
    with ledger.lock(), ledger.lock():
        pass
