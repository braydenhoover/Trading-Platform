"""Build the risk engine's ``RiskState`` from the ledger.

Counters (submit failures, losing round trips) count only events after the
latest operator clear of the kill switch: clearing is the human review that
resets them. Without a clear the switch is set and nothing trades anyway.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from tradeplat.domain.audit import AuditEventType
from tradeplat.execution.kill_switch import read_status
from tradeplat.execution.ledger import Ledger
from tradeplat.execution.records import EquityMark, RoundTripClosed
from tradeplat.risk.inputs import RiskState

MARKET_TZ = ZoneInfo("America/New_York")

_SUBMIT_OUTCOMES = (AuditEventType.ORDER_SUBMITTED, AuditEventType.ORDER_SUBMIT_FAILED)


def last_clear_id(ledger: Ledger) -> int:
    rec = ledger.latest(ledger.streams.kill_switch, (AuditEventType.KILL_SWITCH_CLEARED,))
    return 0 if rec is None else rec.id


def consecutive_submit_failures(ledger: Ledger) -> int:
    outcomes = ledger.by_type(_SUBMIT_OUTCOMES, after_id=last_clear_id(ledger))
    n = 0
    for r in reversed(outcomes):
        if r.event.event_type is not AuditEventType.ORDER_SUBMIT_FAILED:
            break
        n += 1
    return n


def consecutive_losing_round_trips(ledger: Ledger) -> int:
    trips = ledger.events(
        ledger.streams.round_trips,
        (AuditEventType.ROUND_TRIP_CLOSED,),
        after_id=last_clear_id(ledger),
    )
    n = 0
    for r in reversed(trips):
        if RoundTripClosed.model_validate(r.event.payload).pnl >= 0:
            break
        n += 1
    return n


def equity_marks(ledger: Ledger) -> list[EquityMark]:
    return [
        EquityMark.model_validate(r.event.payload)
        for r in ledger.events(ledger.streams.equity, (AuditEventType.EQUITY_MARKED,))
    ]


def build_risk_state(ledger: Ledger, *, now: datetime) -> RiskState:
    recon = ledger.latest(
        ledger.streams.reconciliation,
        (AuditEventType.RECONCILIATION_PASSED, AuditEventType.RECONCILIATION_MISMATCH),
    )
    last_passed = (
        recon.event.occurred_at
        if recon is not None and recon.event.event_type is AuditEventType.RECONCILIATION_PASSED
        else None
    )
    today = now.astimezone(MARKET_TZ).date()
    week = today.isocalendar()[:2]
    marks = equity_marks(ledger)
    start_of_day: Decimal | None = None
    start_of_week: Decimal | None = None
    for m in sorted(marks, key=lambda m: m.session_date):
        if m.session_date == today:
            start_of_day = m.previous_close_equity
        if start_of_week is None and m.session_date.isocalendar()[:2] == week:
            start_of_week = m.previous_close_equity
    peak = max((m.previous_close_equity for m in marks), default=None)
    return RiskState(
        kill_switch_set=read_status(ledger).is_set,
        last_reconciliation_passed_at=last_passed,
        start_of_day_equity=start_of_day,
        start_of_week_equity=start_of_week,
        peak_end_of_day_equity=peak,
        consecutive_losing_round_trips=consecutive_losing_round_trips(ledger),
        consecutive_submit_failures=consecutive_submit_failures(ledger),
    )
