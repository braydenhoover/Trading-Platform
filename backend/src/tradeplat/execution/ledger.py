"""The execution layer's view of the audit trail.

The audit table is the only store the execution layer writes. Platform state
that must survive a restart (kill switch, last reconciliation, equity marks,
round trips) is derived from it, so there is no second, mutable copy to drift.

Platform-wide events live in fixed *streams*: correlation ids derived from a
namespace, one per subject. Order events keep the proposal id as their
correlation id, so one order's story reads back with one query.

``Ledger`` is a protocol with two implementations: ``PostgresLedger`` (runtime)
and ``InMemoryLedger`` (tests). Each append commits on its own, so a crash never
loses an event that was already acted on.
"""

from __future__ import annotations

import threading
from collections.abc import Collection, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid5

from sqlalchemy import Connection, Engine, func, select

from tradeplat.audit import append_event, events_by_type, latest_event, read_events
from tradeplat.domain.audit import AuditEvent, AuditEventType, AuditRecord

# Namespace for the paper account's streams. Tests pass a fresh namespace so
# they never see each other's platform state in the shared audit table.
PAPER_NAMESPACE = UUID("6f1d3c52-6a43-4d1e-9a51-6a7f3b0c0001")

# Key for the Postgres advisory lock that serialises order submission,
# reconciliation and kill-switch changes.
_LOCK_KEY = 0x7472_6164_6570_6C01  # "tradepl" + 1


@dataclass(frozen=True, slots=True)
class Streams:
    namespace: UUID

    def _id(self, name: str) -> UUID:
        return uuid5(self.namespace, name)

    @property
    def kill_switch(self) -> UUID:
        return self._id("kill_switch")

    @property
    def reconciliation(self) -> UUID:
        return self._id("reconciliation")

    @property
    def equity(self) -> UUID:
        return self._id("equity")

    @property
    def round_trips(self) -> UUID:
        return self._id("round_trips")


class Ledger(Protocol):
    @property
    def streams(self) -> Streams: ...

    def lock(self) -> AbstractContextManager[None]: ...

    def append(self, event: AuditEvent) -> AuditRecord: ...

    def latest(
        self, correlation_id: UUID, event_types: Collection[AuditEventType] | None = None
    ) -> AuditRecord | None: ...

    def events(
        self,
        correlation_id: UUID,
        event_types: Collection[AuditEventType] | None = None,
        *,
        after_id: int | None = None,
    ) -> list[AuditRecord]: ...

    def by_type(
        self, event_types: Collection[AuditEventType], *, after_id: int
    ) -> list[AuditRecord]: ...


class _ReentrantLock:
    """In-process re-entrant lock around an outer lock acquired on first entry."""

    def __init__(self) -> None:
        self._rlock = threading.RLock()
        self._depth = 0

    @contextmanager
    def hold(self, acquire: AbstractContextManager[None]) -> Iterator[None]:
        with self._rlock:
            if self._depth:
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return
            with acquire:
                self._depth = 1
                try:
                    yield
                finally:
                    self._depth = 0


class PostgresLedger:
    """Audit-backed ledger on Postgres, as the ``app`` role."""

    def __init__(self, engine: Engine, *, namespace: UUID = PAPER_NAMESPACE) -> None:
        self._engine = engine
        self._streams = Streams(namespace)
        self._lock = _ReentrantLock()

    @property
    def streams(self) -> Streams:
        return self._streams

    @contextmanager
    def _advisory(self) -> Iterator[None]:
        with self._engine.connect() as conn:
            conn.execute(select(func.pg_advisory_lock(_LOCK_KEY)))
            conn.commit()
            try:
                yield
            finally:
                conn.execute(select(func.pg_advisory_unlock(_LOCK_KEY)))
                conn.commit()

    def lock(self) -> AbstractContextManager[None]:
        """Serialise state-changing work across processes (re-entrant in-process)."""
        return self._lock.hold(self._advisory())

    def append(self, event: AuditEvent) -> AuditRecord:
        with self._engine.begin() as conn:
            return append_event(conn, event)

    def _read[T](self, fn: _Reader[T]) -> T:
        with self._engine.connect() as conn:
            return fn(conn)

    def latest(
        self, correlation_id: UUID, event_types: Collection[AuditEventType] | None = None
    ) -> AuditRecord | None:
        return self._read(lambda c: latest_event(c, correlation_id, event_types))

    def events(
        self,
        correlation_id: UUID,
        event_types: Collection[AuditEventType] | None = None,
        *,
        after_id: int | None = None,
    ) -> list[AuditRecord]:
        return self._read(
            lambda c: read_events(c, correlation_id, event_types=event_types, after_id=after_id)
        )

    def by_type(
        self, event_types: Collection[AuditEventType], *, after_id: int
    ) -> list[AuditRecord]:
        return self._read(lambda c: events_by_type(c, event_types, after_id=after_id))


class _Reader[T](Protocol):
    def __call__(self, conn: Connection, /) -> T: ...


class InMemoryLedger:
    """Same semantics as ``PostgresLedger``, in memory. For tests."""

    def __init__(self, *, namespace: UUID = PAPER_NAMESPACE) -> None:
        self._streams = Streams(namespace)
        self.records: list[AuditRecord] = []
        self._lock = _ReentrantLock()

    @property
    def streams(self) -> Streams:
        return self._streams

    def lock(self) -> AbstractContextManager[None]:
        return self._lock.hold(_nothing())

    def append(self, event: AuditEvent) -> AuditRecord:
        if any(r.event.event_id == event.event_id for r in self.records):
            raise ValueError("duplicate event_id")
        record = AuditRecord(id=len(self.records) + 1, recorded_at=datetime.now(UTC), event=event)
        self.records.append(record)
        return record

    def _match(
        self,
        r: AuditRecord,
        correlation_id: UUID | None,
        event_types: Collection[AuditEventType] | None,
        after_id: int | None,
    ) -> bool:
        return (
            (correlation_id is None or r.event.correlation_id == correlation_id)
            and (event_types is None or r.event.event_type in event_types)
            and (after_id is None or r.id > after_id)
        )

    def latest(
        self, correlation_id: UUID, event_types: Collection[AuditEventType] | None = None
    ) -> AuditRecord | None:
        found = [r for r in self.records if self._match(r, correlation_id, event_types, None)]
        return found[-1] if found else None

    def events(
        self,
        correlation_id: UUID,
        event_types: Collection[AuditEventType] | None = None,
        *,
        after_id: int | None = None,
    ) -> list[AuditRecord]:
        return [r for r in self.records if self._match(r, correlation_id, event_types, after_id)]

    def by_type(
        self, event_types: Collection[AuditEventType], *, after_id: int
    ) -> list[AuditRecord]:
        return [r for r in self.records if self._match(r, None, event_types, after_id)]

    def of_type(self, event_type: AuditEventType) -> list[AuditEvent]:
        """Test helper: every event of one type, in order."""
        return [r.event for r in self.records if r.event.event_type is event_type]


@contextmanager
def _nothing() -> Iterator[None]:
    yield
