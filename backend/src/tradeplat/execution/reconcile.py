"""Reconciliation: the broker is the source of truth (RISK_POLICY, CLAUDE.md).

Each run compares what the broker reports with what we expect from the last
passing reconciliation plus the orders we have sent since:

- every broker order must be ours (an approved risk decision for its id);
- every order we track must still be known to the broker;
- filled quantities never go down;
- no short positions;
- each symbol's position change equals the net fills of our orders.

Any issue, seen twice in a row (one retry absorbs a fill landing between two
broker reads), is a mismatch: audited, and the kill switch is set. A pass is
audited with the observed state, which becomes the next baseline, together with
order updates, today's equity mark and any round trip that closed.

The operator may re-baseline after investigating a mismatch: that records the
broker's current state as a pass without comparing (broker is source of truth).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field

from tradeplat.brokers.base import Broker, BrokerError
from tradeplat.domain.audit import AuditEvent, AuditEventType
from tradeplat.domain.market import AccountSnapshot, BrokerSnapshot
from tradeplat.domain.orders import OrderStatus, OrderUpdate
from tradeplat.domain.types import (
    Dec,
    DomainModel,
    NonNegativeDecimal,
    ShortText,
    Side,
    Symbol,
    UtcDatetime,
)
from tradeplat.execution.kill_switch import cancel_open_orders, read_status, set_kill_switch
from tradeplat.execution.ledger import Ledger
from tradeplat.execution.records import EquityMark, OrderSubmitted, RoundTripClosed
from tradeplat.execution.state import MARKET_TZ, equity_marks
from tradeplat.logging import get_logger

log = get_logger(__name__)

RECONCILER = "reconciler"

ZERO = Decimal(0)


class OrderState(DomainModel):
    symbol: Symbol
    side: Side
    status: OrderStatus
    filled: NonNegativeDecimal
    # filled quantity x average fill price
    filled_value: NonNegativeDecimal


class PositionState(DomainModel):
    quantity: Dec
    average_entry_price: NonNegativeDecimal
    # Realised P&L of partial sells while this position has been open.
    realized: Dec = ZERO


class ReconciliationState(DomainModel):
    """Payload of ``reconciliation.passed``: the baseline for the next run."""

    positions: dict[str, PositionState]
    orders: dict[str, OrderState]
    baseline: bool = False
    broker_as_of: UtcDatetime


class ReconciliationMismatch(DomainModel):
    issues: tuple[ShortText, ...] = Field(min_length=1)


@dataclass
class ReconcileResult:
    status: Literal["passed", "mismatch", "unavailable"]
    issues: list[str] = field(default_factory=list)
    round_trips: list[RoundTripClosed] = field(default_factory=list)


@dataclass
class _Observation:
    snapshot: BrokerSnapshot
    account: AccountSnapshot
    updates: dict[str, OrderUpdate | None]


def _previous(ledger: Ledger) -> tuple[ReconciliationState | None, int]:
    rec = ledger.latest(ledger.streams.reconciliation, (AuditEventType.RECONCILIATION_PASSED,))
    if rec is None:
        return None, 0
    return ReconciliationState.model_validate(rec.event.payload), rec.id


def _sent_since(ledger: Ledger, after_id: int) -> dict[str, tuple[str, Side]]:
    sent: dict[str, tuple[str, Side]] = {}
    for r in ledger.by_type((AuditEventType.ORDER_SUBMITTED,), after_id=after_id):
        req = OrderSubmitted.model_validate(r.event.payload).request
        sent[req.client_order_id] = (req.symbol, req.side)
    return sent


def _is_ours(ledger: Ledger, client_order_id: str) -> bool:
    try:
        pid = UUID(client_order_id)
    except ValueError:
        return False
    rec = ledger.latest(pid, (AuditEventType.RISK_DECIDED,))
    if rec is None:
        return False
    decision = rec.event.payload.get("decision")
    return isinstance(decision, dict) and decision.get("approved") is True


def _observe(broker: Broker, tracked: set[str]) -> _Observation:
    snapshot = broker.get_broker_snapshot()
    account = broker.get_account()
    ids = tracked | {o.client_order_id for o in snapshot.orders}
    updates = {cid: broker.get_order(cid) for cid in sorted(ids)}
    return _Observation(snapshot, account, updates)


@dataclass
class _Outcome:
    issues: list[str]
    state: ReconciliationState
    changed: list[OrderUpdate]
    round_trips: list[RoundTripClosed]


def _compare(
    ledger: Ledger,
    prev: ReconciliationState | None,
    info: dict[str, tuple[str, Side]],
    obs: _Observation,
    *,
    baseline: bool,
) -> _Outcome:
    issues: list[str] = []
    snap = obs.snapshot
    for o in snap.orders:
        info.setdefault(o.client_order_id, (o.symbol, o.side))
        if not baseline and not _is_ours(ledger, o.client_order_id):
            issues.append(f"unknown order at broker: {o.client_order_id} {o.side} {o.symbol}")

    prev_orders = prev.orders if prev else {}
    prev_positions = prev.positions if prev else {}
    orders: dict[str, OrderState] = {}
    changed: list[OrderUpdate] = []
    # Net fills and fill values per symbol since the previous pass.
    bought: dict[str, Decimal] = {}
    bought_value: dict[str, Decimal] = {}
    sold: dict[str, Decimal] = {}
    sold_value: dict[str, Decimal] = {}

    for cid, update in obs.updates.items():
        if update is None:
            if not baseline:
                issues.append(f"order {cid} is not known to the broker")
            continue
        symbol, side = info[cid]
        value = update.filled_quantity * (update.average_fill_price or ZERO)
        ostate = OrderState(
            symbol=symbol,
            side=side,
            status=update.status,
            filled=update.filled_quantity,
            filled_value=value,
        )
        orders[cid] = ostate
        before = prev_orders.get(cid)
        if before is None or (before.status, before.filled) != (ostate.status, ostate.filled):
            changed.append(update)
        d_qty = ostate.filled - (before.filled if before else ZERO)
        d_val = ostate.filled_value - (before.filled_value if before else ZERO)
        if d_qty < 0 and not baseline:
            issues.append(f"order {cid} filled quantity went down")
        qty_map, val_map = (bought, bought_value) if side is Side.BUY else (sold, sold_value)
        qty_map[symbol] = qty_map.get(symbol, ZERO) + d_qty
        val_map[symbol] = val_map.get(symbol, ZERO) + d_val

    actual = {p.symbol: p for p in snap.positions}
    positions: dict[str, PositionState] = {}
    round_trips: list[RoundTripClosed] = []
    for symbol in sorted(set(actual) | set(prev_positions) | set(bought) | set(sold)):
        p = actual.get(symbol)
        qty = p.quantity if p else ZERO
        if qty < 0:
            issues.append(f"short position in {symbol}: {qty}")
            continue
        before_pos = prev_positions.get(symbol)
        prev_qty = before_pos.quantity if before_pos else ZERO
        b, s = bought.get(symbol, ZERO), sold.get(symbol, ZERO)
        if not baseline and prev is not None and prev_qty + b - s != qty:
            issues.append(
                f"{symbol}: broker position {qty}, expected {prev_qty + b - s} "
                f"(previous {prev_qty}, bought {b}, sold {s})"
            )
            continue
        # Average-cost realised P&L of this window's sells (buys assumed first).
        realized = before_pos.realized if before_pos else ZERO
        if s > 0 and not baseline:
            cost = before_pos.quantity * before_pos.average_entry_price if before_pos else ZERO
            cost += bought_value.get(symbol, ZERO)
            held = prev_qty + b
            avg = cost / held if held else ZERO
            realized += sold_value.get(symbol, ZERO) - s * avg
        if qty == 0:
            if (prev_qty > 0 or s > 0) and not baseline and prev is not None:
                round_trips.append(RoundTripClosed(symbol=symbol, pnl=realized))
            continue
        positions[symbol] = PositionState(
            quantity=qty,
            average_entry_price=p.average_entry_price if p else ZERO,
            realized=realized,
        )

    # Only orders that can still change are carried into the next baseline.
    carried = {cid: o for cid, o in orders.items() if not o.status.is_terminal}
    carried.update(
        {cid: o for cid, o in orders.items() if cid in {x.client_order_id for x in snap.orders}}
    )
    state = ReconciliationState(
        positions=positions,
        orders=carried,
        baseline=baseline or prev is None,
        broker_as_of=snap.as_of,
    )
    return _Outcome(issues, state, changed, round_trips)


def reconcile(
    ledger: Ledger,
    broker: Broker,
    *,
    clock: Callable[[], datetime],
    rebaseline_by: str | None = None,
    attempts: int = 2,
) -> ReconcileResult:
    """One reconciliation run. ``rebaseline_by`` (operator only) accepts the broker's state."""
    if rebaseline_by is not None and rebaseline_by != "operator":
        raise ValueError("only the operator may re-baseline")
    baseline = rebaseline_by is not None
    with ledger.lock():
        prev, prev_id = _previous(ledger)
        info = _sent_since(ledger, prev_id)
        if prev:
            info.update(
                {cid: (o.symbol, o.side) for cid, o in prev.orders.items() if cid not in info}
            )
        tracked = set(info)
        for attempt in range(1, max(1, attempts) + 1):
            try:
                obs = _observe(broker, tracked)
            except BrokerError as e:
                log.warning("reconcile.unavailable", error=f"{type(e).__name__}: {e}")
                return ReconcileResult(status="unavailable", issues=[str(e)])
            outcome = _compare(ledger, prev, dict(info), obs, baseline=baseline)
            if not outcome.issues or attempt >= attempts:
                break
        now = clock()
        if outcome.issues:
            ledger.append(
                AuditEvent.of(
                    event_type=AuditEventType.RECONCILIATION_MISMATCH,
                    actor=RECONCILER,
                    correlation_id=ledger.streams.reconciliation,
                    occurred_at=now,
                    subject=ReconciliationMismatch(issues=tuple(i[:2000] for i in outcome.issues)),
                )
            )
            log.error("reconcile.mismatch", issues=outcome.issues)
            set_kill_switch(
                ledger,
                broker,
                actor=RECONCILER,
                reason="reconciliation mismatch: " + "; ".join(outcome.issues),
                now=now,
            )
            return ReconcileResult(status="mismatch", issues=outcome.issues)

        for update in outcome.changed:
            if not _is_uuid(update.client_order_id):
                continue  # only possible in an operator re-baseline; not an order of ours
            ledger.append(
                AuditEvent.of(
                    event_type=AuditEventType.ORDER_UPDATED,
                    actor=broker.actor,
                    correlation_id=UUID(update.client_order_id),
                    occurred_at=now,
                    subject=update,
                )
            )
        for trip in outcome.round_trips:
            ledger.append(
                AuditEvent.of(
                    event_type=AuditEventType.ROUND_TRIP_CLOSED,
                    actor=RECONCILER,
                    correlation_id=ledger.streams.round_trips,
                    occurred_at=now,
                    subject=trip,
                )
            )
        _mark_equity(ledger, obs.account, now)
        ledger.append(
            AuditEvent.of(
                event_type=AuditEventType.RECONCILIATION_PASSED,
                actor=rebaseline_by or RECONCILER,
                correlation_id=ledger.streams.reconciliation,
                occurred_at=now,
                subject=outcome.state,
            )
        )
        # While the switch is set, nothing may stay open (RISK_POLICY).
        if read_status(ledger).is_set and any(o.is_open for o in obs.snapshot.orders):
            cancel_open_orders(ledger, broker, now=now)
        return ReconcileResult(status="passed", round_trips=outcome.round_trips)


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _mark_equity(ledger: Ledger, account: AccountSnapshot, now: datetime) -> None:
    if account.previous_close_equity is None:
        return
    today = now.astimezone(MARKET_TZ).date()
    if any(m.session_date == today for m in equity_marks(ledger)):
        return
    ledger.append(
        AuditEvent.of(
            event_type=AuditEventType.EQUITY_MARKED,
            actor=RECONCILER,
            correlation_id=ledger.streams.equity,
            occurred_at=now,
            subject=EquityMark(
                session_date=today, previous_close_equity=account.previous_close_equity
            ),
        )
    )
