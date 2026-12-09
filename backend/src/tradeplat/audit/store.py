"""Write and read audit events. Callers pass a Connection so an audit write can
share a transaction with the work it records."""

from __future__ import annotations

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Column,
    Connection,
    DateTime,
    Identity,
    MetaData,
    Row,
    Table,
    Text,
    Uuid,
    func,
    insert,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB

from tradeplat.domain.audit import AuditEvent, AuditEventType, AuditRecord

SCHEMA = "trading"
metadata = MetaData(schema=SCHEMA)

# Mirrors migration 0002. tests/integration/test_audit_store.py checks they agree.
audit_event = Table(
    "audit_event",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("event_id", Uuid, nullable=False, unique=True),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("recorded_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("event_type", Text, nullable=False),
    Column("actor", Text, nullable=False),
    Column("correlation_id", Uuid, nullable=False),
    Column("payload", JSONB, nullable=False),
)

_EVENT_COLUMNS = ("event_id", "event_type", "actor", "correlation_id", "occurred_at", "payload")


def append_event(conn: Connection, event: AuditEvent) -> AuditRecord:
    """Insert one event. The database assigns ``id`` and ``recorded_at``."""
    values = event.model_dump(mode="python")
    values["event_type"] = event.event_type.value
    row = conn.execute(
        insert(audit_event)
        .values({c: values[c] for c in _EVENT_COLUMNS})
        .returning(audit_event.c.id, audit_event.c.recorded_at)
    ).one()
    return AuditRecord(id=row.id, recorded_at=row.recorded_at, event=event)


def read_events(
    conn: Connection,
    correlation_id: UUID,
    *,
    event_types: Collection[AuditEventType] | None = None,
    after_id: int | None = None,
) -> list[AuditRecord]:
    """Events for one correlation id, in insertion order, optionally filtered."""
    query = select(audit_event).where(audit_event.c.correlation_id == correlation_id)
    if event_types is not None:
        query = query.where(audit_event.c.event_type.in_([t.value for t in event_types]))
    if after_id is not None:
        query = query.where(audit_event.c.id > after_id)
    rows = conn.execute(query.order_by(audit_event.c.id)).all()
    return [_to_record(r) for r in rows]


def latest_event(
    conn: Connection,
    correlation_id: UUID,
    event_types: Collection[AuditEventType] | None = None,
) -> AuditRecord | None:
    """The most recent event for one correlation id (optionally of given types)."""
    query = select(audit_event).where(audit_event.c.correlation_id == correlation_id)
    if event_types is not None:
        query = query.where(audit_event.c.event_type.in_([t.value for t in event_types]))
    row = conn.execute(query.order_by(audit_event.c.id.desc()).limit(1)).one_or_none()
    return None if row is None else _to_record(row)


def events_by_type(
    conn: Connection, event_types: Collection[AuditEventType], *, after_id: int
) -> list[AuditRecord]:
    """Events of the given types across all correlation ids with ``id > after_id``."""
    rows = conn.execute(
        select(audit_event)
        .where(audit_event.c.event_type.in_([t.value for t in event_types]))
        .where(audit_event.c.id > after_id)
        .order_by(audit_event.c.id)
    ).all()
    return [_to_record(r) for r in rows]


def _to_record(row: Row[tuple[object, ...]]) -> AuditRecord:
    m = row._mapping
    return AuditRecord.model_validate(
        {
            "id": m["id"],
            "recorded_at": m["recorded_at"],
            "event": {c: m[c] for c in _EVENT_COLUMNS},
        }
    )
