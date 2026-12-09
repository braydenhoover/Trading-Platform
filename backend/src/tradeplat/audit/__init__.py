"""Append-only audit store (Postgres, SQLAlchemy Core).

The ``app`` role may only SELECT and INSERT (no UPDATE, DELETE or TRUNCATE), and
a trigger blocks mutation for every role. See migration 0002 and docs/SECURITY.
"""

from tradeplat.audit.store import (
    append_event,
    audit_event,
    events_by_type,
    latest_event,
    read_events,
)

__all__ = ["append_event", "audit_event", "events_by_type", "latest_event", "read_events"]
