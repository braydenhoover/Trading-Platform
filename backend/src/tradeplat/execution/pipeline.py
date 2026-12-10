"""The order path: proposal -> risk engine -> broker -> audit trail.

Every step is written to the audit trail under the proposal id, so one query
tells who proposed the order, which checks ran, what was sent and what came back.

- Inputs come from the broker (source of truth) and the ledger. A failed broker
  read becomes a missing input, and the engine rejects (fails closed).
- Kill-switch reasons from ``assess()`` set the kill switch (D-029).
- A submit whose outcome is unclear is looked up by ``client_order_id`` before
  anything is decided; the id is the proposal id, so a retry cannot duplicate.
- Consecutive submit failures at the RISK_POLICY limit set the kill switch.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from tradeplat.brokers.base import Broker, BrokerError, OrderRejected
from tradeplat.domain.audit import AuditEvent, AuditEventType
from tradeplat.domain.orders import OrderProposal, OrderRequest, OrderUpdate, RiskDecision
from tradeplat.domain.types import DomainModel
from tradeplat.execution.kill_switch import set_kill_switch
from tradeplat.execution.ledger import Ledger
from tradeplat.execution.records import OrderSubmitFailed, OrderSubmitted
from tradeplat.execution.state import MARKET_TZ, build_risk_state, consecutive_submit_failures
from tradeplat.logging import get_logger
from tradeplat.risk.engine import assess
from tradeplat.risk.inputs import RiskInputs
from tradeplat.risk.limits import PAPER_LIMITS, RiskLimits

log = get_logger(__name__)

RISK_ENGINE = "risk_engine"
EXECUTION = "execution"

Outcome = Literal["rejected", "submitted", "failed"]


class DuplicateProposal(Exception):
    """This proposal id was already judged. Proposals are processed once."""


@dataclass(frozen=True, slots=True)
class PipelineResult:
    decision: RiskDecision
    outcome: Outcome
    update: OrderUpdate | None
    kill_switch_reasons: tuple[str, ...]


def _read[T](name: str, fn: Callable[[], T]) -> T | None:
    try:
        return fn()
    except BrokerError as e:
        log.warning("pipeline.input_unavailable", input=name, error=f"{type(e).__name__}: {e}")
        return None


def gather_inputs(ledger: Ledger, broker: Broker, symbol: str, *, now: datetime) -> RiskInputs:
    today = now.astimezone(MARKET_TZ).date()
    return RiskInputs(
        account=_read("account", broker.get_account),
        broker=_read("positions", broker.get_broker_snapshot),
        quote=_read("quote", lambda: broker.get_quote(symbol)),
        asset=_read("asset", lambda: broker.get_asset(symbol)),
        session=_read("calendar", lambda: broker.get_session(today)),
        state=build_risk_state(ledger, now=now),
    )


def _audit(
    ledger: Ledger,
    event_type: AuditEventType,
    actor: str,
    proposal: OrderProposal,
    subject: DomainModel,
    now: datetime,
) -> None:
    ledger.append(
        AuditEvent.of(
            event_type=event_type,
            actor=actor,
            correlation_id=proposal.proposal_id,
            occurred_at=now,
            subject=subject,
        )
    )


def handle_proposal(
    ledger: Ledger,
    broker: Broker,
    proposal: OrderProposal,
    *,
    clock: Callable[[], datetime],
    limits: RiskLimits = PAPER_LIMITS,
) -> PipelineResult:
    with ledger.lock():
        if ledger.latest(proposal.proposal_id, (AuditEventType.RISK_DECIDED,)) is not None:
            raise DuplicateProposal(f"proposal {proposal.proposal_id} was already judged")
        _audit(
            ledger,
            AuditEventType.PROPOSAL_RECEIVED,
            proposal.proposed_by,
            proposal,
            proposal,
            clock(),
        )
        inputs = gather_inputs(ledger, broker, proposal.symbol, now=clock())
        now = clock()
        assessment = assess(proposal, inputs, now=now, limits=limits)
        _audit(ledger, AuditEventType.RISK_DECIDED, RISK_ENGINE, proposal, assessment, now)
        reasons = assessment.kill_switch_reasons
        if reasons:
            set_kill_switch(ledger, broker, actor=RISK_ENGINE, reason="; ".join(reasons), now=now)
        decision = assessment.decision
        if not decision.approved:
            log.info("pipeline.rejected", proposal_id=str(proposal.proposal_id))
            return PipelineResult(decision, "rejected", None, reasons)

        request = OrderRequest.from_approved(proposal, decision)
        update = _submit(ledger, broker, proposal, request, clock)
        if update is None:
            failures = consecutive_submit_failures(ledger)
            if failures >= limits.max_consecutive_submit_failures:
                set_kill_switch(
                    ledger,
                    broker,
                    actor=EXECUTION,
                    reason=f"{failures} consecutive submit failures",
                    now=clock(),
                )
            return PipelineResult(decision, "failed", None, reasons)
        return PipelineResult(decision, "submitted", update, reasons)


def _submit(
    ledger: Ledger,
    broker: Broker,
    proposal: OrderProposal,
    request: OrderRequest,
    clock: Callable[[], datetime],
) -> OrderUpdate | None:
    """Submit once. Returns the broker's update, or None if no order exists."""
    try:
        update = broker.submit_order(request)
    except BrokerError as e:
        error = f"{type(e).__name__}: {e}"[:2000]
        code = e.code if isinstance(e, OrderRejected) else None
        try:
            found = broker.get_order(request.client_order_id)
        except BrokerError as lookup_error:
            log.error("pipeline.lookup_failed", error=str(lookup_error))
            failed = OrderSubmitFailed(request=request, outcome="unknown", error=error, code=code)
            _audit(
                ledger, AuditEventType.ORDER_SUBMIT_FAILED, broker.actor, proposal, failed, clock()
            )
            return None
        if found is None:
            outcome: Literal["refused", "not_found"] = (
                "refused" if isinstance(e, OrderRejected) else "not_found"
            )
            failed = OrderSubmitFailed(request=request, outcome=outcome, error=error, code=code)
            _audit(
                ledger, AuditEventType.ORDER_SUBMIT_FAILED, broker.actor, proposal, failed, clock()
            )
            log.warning("pipeline.submit_failed", outcome=outcome, error=error)
            return None
        submitted = OrderSubmitted(request=request, update=found, found_by_lookup=True)
        _audit(ledger, AuditEventType.ORDER_SUBMITTED, broker.actor, proposal, submitted, clock())
        return found
    submitted = OrderSubmitted(request=request, update=update)
    _audit(ledger, AuditEventType.ORDER_SUBMITTED, broker.actor, proposal, submitted, clock())
    log.info("pipeline.submitted", client_order_id=request.client_order_id)
    return update
