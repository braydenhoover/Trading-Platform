"""Audit events: the record of who proposed what, which checks ran, what was sent,
and what came back. Pure; persistence lives in ``tradeplat.audit``.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Self
from uuid import UUID, uuid4

from pydantic import AfterValidator, BaseModel, Field, JsonValue

from tradeplat.domain.types import Actor, DomainModel, UtcDatetime


class AuditEventType(StrEnum):
    PROPOSAL_RECEIVED = "proposal.received"
    RISK_DECIDED = "risk.decided"
    ORDER_SUBMITTED = "order.submitted"
    ORDER_SUBMIT_FAILED = "order.submit_failed"
    ORDER_UPDATED = "order.updated"
    FILL_RECEIVED = "fill.received"
    RECONCILIATION_PASSED = "reconciliation.passed"
    RECONCILIATION_MISMATCH = "reconciliation.mismatch"
    KILL_SWITCH_SET = "kill_switch.set"
    KILL_SWITCH_CLEARED = "kill_switch.cleared"
    KILL_SWITCH_ORDERS_CANCELED = "kill_switch.orders_canceled"
    EQUITY_MARKED = "equity.marked"
    ROUND_TRIP_CLOSED = "round_trip.closed"


def _reject_floats(value: Any, path: str = "payload") -> None:
    if isinstance(value, float):
        raise ValueError(f"{path} is a float; money and quantities must be Decimal strings")
    if isinstance(value, dict):
        for k, v in value.items():
            _reject_floats(v, f"{path}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _reject_floats(v, f"{path}[{i}]")


def _float_free(value: dict[str, JsonValue]) -> dict[str, JsonValue]:
    _reject_floats(value)
    return value


Payload = Annotated[dict[str, JsonValue], AfterValidator(_float_free)]


class AuditEvent(DomainModel):
    event_id: UUID = Field(default_factory=uuid4)
    event_type: AuditEventType
    actor: Actor
    # Ties one order's events together; for the order path it is the proposal_id.
    correlation_id: UUID
    occurred_at: UtcDatetime
    payload: Payload

    @classmethod
    def of(
        cls,
        *,
        event_type: AuditEventType,
        actor: str,
        correlation_id: UUID,
        occurred_at: datetime,
        subject: BaseModel,
    ) -> Self:
        """Build an event whose payload is a domain model, Decimals kept as strings."""
        return cls(
            event_type=event_type,
            actor=actor,
            correlation_id=correlation_id,
            occurred_at=occurred_at,
            payload=subject.model_dump(mode="json"),
        )


class AuditRecord(DomainModel):
    """An event as stored: the database assigns ``id`` (total order) and ``recorded_at``."""

    id: int = Field(gt=0)
    recorded_at: UtcDatetime
    event: AuditEvent
