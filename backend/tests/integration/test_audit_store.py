"""P1-2/P1-3 guard tests: the audit table is append-only for every role, and the
store round-trips domain events exactly."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from tradeplat.audit import append_event, audit_event, read_events
from tradeplat.domain import (
    AuditEvent,
    AuditEventType,
    CheckResult,
    OrderProposal,
    OrderRequest,
    RiskDecision,
    Side,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("migrated")]

T0 = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)


def _proposal() -> OrderProposal:
    return OrderProposal(
        proposal_id=uuid4(),
        proposed_by="operator",
        created_at=T0,
        symbol="BRK.B",
        side=Side.BUY,
        quantity=Decimal("0.1"),
        limit_price=Decimal("412.3456"),
        rationale="integration test",
    )


def _one_event(app_engine: Engine) -> UUID:
    p = _proposal()
    with app_engine.begin() as conn:
        append_event(
            conn,
            AuditEvent.of(
                event_type=AuditEventType.PROPOSAL_RECEIVED,
                actor="operator",
                correlation_id=p.proposal_id,
                occurred_at=T0,
                subject=p,
            ),
        )
    return p.proposal_id


def test_full_order_story_round_trips_exactly(app_engine: Engine) -> None:
    p = _proposal()
    decision = RiskDecision(
        proposal_id=p.proposal_id,
        decided_at=T0,
        approved=True,
        checks=(CheckResult(name="limit_order_only", passed=True),),
    )
    request = OrderRequest.from_approved(p, decision)
    story = [
        (AuditEventType.PROPOSAL_RECEIVED, "operator", p),
        (AuditEventType.RISK_DECIDED, "risk_engine", decision),
        (AuditEventType.ORDER_SUBMITTED, "broker:fake", request),
    ]
    with app_engine.begin() as conn:
        written = [
            append_event(
                conn,
                AuditEvent.of(
                    event_type=t, actor=a, correlation_id=p.proposal_id, occurred_at=T0, subject=s
                ),
            )
            for t, a, s in story
        ]
    with app_engine.connect() as conn:
        read = read_events(conn, p.proposal_id)

    assert read == written
    assert [r.event.event_type for r in read] == [t for t, _, _ in story]
    assert [r.id for r in read] == sorted(r.id for r in read)
    assert OrderProposal.model_validate(read[0].event.payload) == p
    assert RiskDecision.model_validate(read[1].event.payload) == decision
    assert OrderRequest.model_validate(read[2].event.payload) == request
    assert read[2].event.payload["limit_price"] == "412.3456"


def test_read_is_scoped_to_correlation_id(app_engine: Engine) -> None:
    a, b = _one_event(app_engine), _one_event(app_engine)
    with app_engine.connect() as conn:
        assert [r.event.correlation_id for r in read_events(conn, a)] == [a]
        assert [r.event.correlation_id for r in read_events(conn, b)] == [b]
        assert read_events(conn, uuid4()) == []


def _append_then_fail(app_engine: Engine, p: OrderProposal) -> None:
    with app_engine.begin() as conn:
        append_event(
            conn,
            AuditEvent.of(
                event_type=AuditEventType.PROPOSAL_RECEIVED,
                actor="operator",
                correlation_id=p.proposal_id,
                occurred_at=T0,
                subject=p,
            ),
        )
        raise RuntimeError("caller failed")


def test_audit_write_rolls_back_with_its_transaction(app_engine: Engine) -> None:
    p = _proposal()
    with pytest.raises(RuntimeError, match="caller failed"):
        _append_then_fail(app_engine, p)
    with app_engine.connect() as conn:
        assert read_events(conn, p.proposal_id) == []


def test_duplicate_event_id_rejected(app_engine: Engine) -> None:
    e = AuditEvent(
        event_type=AuditEventType.KILL_SWITCH_SET,
        actor="operator",
        correlation_id=uuid4(),
        occurred_at=T0,
        payload={"reason": "test"},
    )
    with app_engine.begin() as conn:
        append_event(conn, e)
    with pytest.raises(IntegrityError), app_engine.begin() as conn:
        append_event(conn, e)


# ---------- append-only guards ----------

MUTATIONS = [
    "UPDATE trading.audit_event SET actor = 'tampered' WHERE correlation_id = :cid",
    "DELETE FROM trading.audit_event WHERE correlation_id = :cid",
    "TRUNCATE trading.audit_event",
    "DROP TABLE trading.audit_event",
    "ALTER TABLE trading.audit_event DISABLE TRIGGER ALL",
]


@pytest.mark.parametrize("stmt", MUTATIONS)
def test_app_cannot_mutate_audit(app_engine: Engine, stmt: str) -> None:
    cid = _one_event(app_engine)
    denied = "permission denied|must be owner"
    with app_engine.connect() as conn, pytest.raises(ProgrammingError, match=denied):
        conn.execute(text(stmt), {"cid": cid})
    with app_engine.connect() as conn:
        assert [r.event.actor for r in read_events(conn, cid)] == ["operator"]


@pytest.mark.parametrize("stmt", MUTATIONS[:3])
def test_trigger_blocks_owner_too(app_engine: Engine, owner_engine: Engine, stmt: str) -> None:
    cid = _one_event(app_engine)
    with owner_engine.connect() as conn, pytest.raises(DBAPIError, match="append-only"):
        conn.execute(text(stmt), {"cid": cid})
    with app_engine.connect() as conn:
        assert len(read_events(conn, cid)) == 1


@pytest.mark.parametrize(
    ("column", "value"),
    [("recorded_at", "'2000-01-01T00:00:00Z'"), ("id", "1")],
)
def test_app_cannot_set_server_assigned_columns(
    app_engine: Engine, column: str, value: str
) -> None:
    stmt = (
        f"INSERT INTO trading.audit_event "
        f"(event_id, occurred_at, event_type, actor, correlation_id, payload, {column}) "
        f"VALUES (gen_random_uuid(), now(), 'proposal.received', 'operator', "
        f"gen_random_uuid(), '{{}}'::jsonb, {value})"
    )
    with app_engine.connect() as conn, pytest.raises(ProgrammingError):
        conn.execute(text(stmt))


@pytest.mark.parametrize(
    ("event_type", "payload"),
    [("Bad Type", "'{}'"), ("proposal.received", "'[]'")],
)
def test_db_checks_reject_malformed_rows(app_engine: Engine, event_type: str, payload: str) -> None:
    stmt = text(
        "INSERT INTO trading.audit_event "
        "(event_id, occurred_at, event_type, actor, correlation_id, payload) "
        f"VALUES (gen_random_uuid(), now(), :t, 'operator', gen_random_uuid(), {payload}::jsonb)"
    )
    with app_engine.connect() as conn, pytest.raises(IntegrityError):
        conn.execute(stmt, {"t": event_type})


def test_core_table_matches_migration(owner_engine: Engine) -> None:
    columns = inspect(owner_engine).get_columns("audit_event", schema="trading")
    db = {c["name"]: c["nullable"] for c in columns}
    code = {c.name: c.nullable for c in audit_event.columns}
    assert db == code
