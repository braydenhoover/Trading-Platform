"""The kill switch (RISK_POLICY, Kill switch).

- State is derived from the latest ``kill_switch.*`` event in the audit trail.
  No event at all means set: the system starts safe.
- Set by: reconciliation mismatch, loss limits, submit failures, startup, operator.
  Setting writes the event first (so it is durable), then cancels open orders.
  Positions are never touched: flattening is a human decision.
- Cleared only by the operator, and only after a reconciliation passed since it
  was set and within the reconciliation freshness limit. Never automatically.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from tradeplat.brokers.base import Broker, BrokerError
from tradeplat.domain.audit import AuditEvent, AuditEventType
from tradeplat.domain.types import DomainModel, ShortText
from tradeplat.execution.ledger import Ledger
from tradeplat.logging import get_logger
from tradeplat.risk.limits import PAPER_LIMITS, RiskLimits

log = get_logger(__name__)

OPERATOR = "operator"

_SWITCH_EVENTS = (AuditEventType.KILL_SWITCH_SET, AuditEventType.KILL_SWITCH_CLEARED)


class KillSwitchChange(DomainModel):
    reason: ShortText


class OrdersCanceled(DomainModel):
    outcome: Literal["ok", "failed"]
    error: ShortText | None = None


class KillSwitchError(Exception):
    """A kill-switch change was refused."""


@dataclass(frozen=True, slots=True)
class KillSwitchStatus:
    is_set: bool
    reason: str
    actor: str | None
    changed_at: datetime | None
    # Audit id of the event that put the switch in this state (None: default).
    record_id: int | None


def read_status(ledger: Ledger) -> KillSwitchStatus:
    record = ledger.latest(ledger.streams.kill_switch, _SWITCH_EVENTS)
    if record is None:
        return KillSwitchStatus(
            is_set=True,
            reason="no kill switch record: set by default",
            actor=None,
            changed_at=None,
            record_id=None,
        )
    e = record.event
    return KillSwitchStatus(
        is_set=e.event_type is AuditEventType.KILL_SWITCH_SET,
        reason=str(e.payload.get("reason", "")),
        actor=e.actor,
        changed_at=e.occurred_at,
        record_id=record.id,
    )


def set_kill_switch(
    ledger: Ledger, broker: Broker | None, *, actor: str, reason: str, now: datetime
) -> KillSwitchStatus:
    """Set the switch (always audited, even if already set), then cancel open orders."""
    with ledger.lock():
        record = ledger.append(
            AuditEvent.of(
                event_type=AuditEventType.KILL_SWITCH_SET,
                actor=actor,
                correlation_id=ledger.streams.kill_switch,
                occurred_at=now,
                subject=KillSwitchChange(reason=reason[:2000]),
            )
        )
        log.warning("kill_switch.set", actor=actor, reason=reason)
        if broker is not None:
            cancel_open_orders(ledger, broker, now=now)
    return KillSwitchStatus(
        is_set=True, reason=reason, actor=actor, changed_at=now, record_id=record.id
    )


def cancel_open_orders(ledger: Ledger, broker: Broker, *, now: datetime) -> bool:
    """Ask the broker to cancel every open order and audit the outcome."""
    try:
        broker.cancel_all_orders()
        result = OrdersCanceled(outcome="ok")
    except BrokerError as e:
        result = OrdersCanceled(outcome="failed", error=f"{type(e).__name__}: {e}"[:2000])
        log.error("kill_switch.cancel_failed", error=result.error)
    ledger.append(
        AuditEvent.of(
            event_type=AuditEventType.KILL_SWITCH_ORDERS_CANCELED,
            actor=broker.actor,
            correlation_id=ledger.streams.kill_switch,
            occurred_at=now,
            subject=result,
        )
    )
    return result.outcome == "ok"


def clear_kill_switch(
    ledger: Ledger,
    *,
    actor: str,
    reason: str,
    now: datetime,
    limits: RiskLimits = PAPER_LIMITS,
) -> KillSwitchStatus:
    """Clear the switch. Operator only, after a fresh passing reconciliation."""
    if actor != OPERATOR:
        raise KillSwitchError(f"only the operator may clear the kill switch, not {actor!r}")
    if not reason.strip():
        raise KillSwitchError("a reason is required")
    with ledger.lock():
        status = read_status(ledger)
        if not status.is_set:
            raise KillSwitchError("kill switch is not set")
        recon = ledger.latest(
            ledger.streams.reconciliation,
            (AuditEventType.RECONCILIATION_PASSED, AuditEventType.RECONCILIATION_MISMATCH),
        )
        if recon is None or recon.event.event_type is not AuditEventType.RECONCILIATION_PASSED:
            raise KillSwitchError("the latest reconciliation did not pass")
        if status.record_id is not None and recon.id < status.record_id:
            raise KillSwitchError("no reconciliation has passed since the kill switch was set")
        age = now - recon.event.occurred_at
        if age > limits.max_reconciliation_age:
            raise KillSwitchError(
                f"last passing reconciliation is {age} old, limit {limits.max_reconciliation_age}"
            )
        record = ledger.append(
            AuditEvent.of(
                event_type=AuditEventType.KILL_SWITCH_CLEARED,
                actor=actor,
                correlation_id=ledger.streams.kill_switch,
                occurred_at=now,
                subject=KillSwitchChange(reason=reason[:2000]),
            )
        )
        log.warning("kill_switch.cleared", actor=actor, reason=reason)
    return KillSwitchStatus(
        is_set=False, reason=reason, actor=actor, changed_at=now, record_id=record.id
    )
