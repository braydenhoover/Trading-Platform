"""Phase 4: the Postgres ledger behaves like the in-memory one, and its lock
excludes other processes."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import Engine, func, select

from tradeplat.brokers.fake import FakeBroker
from tradeplat.domain import AuditEvent, AuditEventType
from tradeplat.domain.types import DomainModel
from tradeplat.execution.kill_switch import clear_kill_switch, read_status, set_kill_switch
from tradeplat.execution.ledger import _LOCK_KEY, PostgresLedger

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("migrated")]

NOW = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)


class _Empty(DomainModel):
    pass


@pytest.fixture
def ledger(app_engine: Engine) -> PostgresLedger:
    return PostgresLedger(app_engine, namespace=uuid4())


def _event(ledger: PostgresLedger, t: AuditEventType) -> AuditEvent:
    return AuditEvent.of(
        event_type=t,
        actor="reconciler",
        correlation_id=ledger.streams.reconciliation,
        occurred_at=NOW,
        subject=_Empty(),
    )


def test_latest_events_and_by_type(ledger: PostgresLedger) -> None:
    assert ledger.latest(ledger.streams.reconciliation) is None
    a = ledger.append(_event(ledger, AuditEventType.RECONCILIATION_PASSED))
    b = ledger.append(_event(ledger, AuditEventType.RECONCILIATION_MISMATCH))
    latest = ledger.latest(ledger.streams.reconciliation)
    assert latest is not None
    assert latest.id == b.id
    only_passed = ledger.latest(
        ledger.streams.reconciliation, (AuditEventType.RECONCILIATION_PASSED,)
    )
    assert only_passed is not None
    assert only_passed.id == a.id
    assert [r.id for r in ledger.events(ledger.streams.reconciliation)] == [a.id, b.id]
    assert [r.id for r in ledger.events(ledger.streams.reconciliation, after_id=a.id)] == [b.id]
    got = ledger.by_type((AuditEventType.RECONCILIATION_MISMATCH,), after_id=a.id)
    assert [r.id for r in got] == [b.id]


def test_streams_are_isolated_by_namespace(app_engine: Engine) -> None:
    one = PostgresLedger(app_engine, namespace=uuid4())
    two = PostgresLedger(app_engine, namespace=uuid4())
    one.append(_event(one, AuditEventType.RECONCILIATION_PASSED))
    assert two.latest(two.streams.reconciliation) is None


def test_lock_excludes_other_sessions_and_is_reentrant(
    ledger: PostgresLedger, app_engine: Engine
) -> None:
    def try_lock() -> bool:
        with app_engine.connect() as conn:
            got = bool(conn.execute(select(func.pg_try_advisory_lock(_LOCK_KEY))).scalar_one())
            if got:
                conn.execute(select(func.pg_advisory_unlock(_LOCK_KEY)))
            return got

    with ledger.lock():
        assert not try_lock()
        with ledger.lock():
            assert not try_lock()
        assert not try_lock()
    assert try_lock()


def test_kill_switch_on_postgres(ledger: PostgresLedger) -> None:
    broker = FakeBroker(clock=lambda: NOW, cash=Decimal("1000"))
    assert read_status(ledger).is_set
    set_kill_switch(ledger, broker, actor="operator", reason="startup", now=NOW)
    ledger.append(_event(ledger, AuditEventType.RECONCILIATION_PASSED))
    clear_kill_switch(ledger, actor="operator", reason="armed", now=NOW)
    status = read_status(ledger)
    assert not status.is_set
    assert status.actor == "operator"
    set_kill_switch(ledger, broker, actor="reconciler", reason="mismatch", now=NOW)
    assert read_status(ledger).is_set
