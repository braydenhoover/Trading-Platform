"""Order-path domain model: proposal -> risk decision -> order request -> broker reports.

Pure value objects. The broker is the source of truth for order state; these
types describe what we proposed, decided and sent, and what the broker said.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from tradeplat.domain.types import (
    Actor,
    Dec,
    DomainModel,
    NonNegativeDecimal,
    PositiveDecimal,
    ShortText,
    Side,
    Symbol,
    UtcDatetime,
)


class OrderProposal(DomainModel):
    """A request to trade. Anything may propose; only the risk engine approves."""

    proposal_id: UUID
    proposed_by: Actor
    created_at: UtcDatetime
    symbol: Symbol
    side: Side
    quantity: PositiveDecimal
    limit_price: PositiveDecimal
    # Limit orders only, regular hours only (D-004). No other values exist.
    order_type: Literal["limit"] = "limit"
    time_in_force: Literal["day"] = "day"
    rationale: ShortText | None = None


class CheckResult(DomainModel):
    """One risk check's verdict, kept for the audit trail."""

    name: str = Field(min_length=1, max_length=100)
    passed: bool
    detail: ShortText = ""


class RiskDecision(DomainModel):
    """The risk engine's verdict on one proposal.

    Fails closed: a decision is approved only if at least one check ran and
    every check passed. Any other combination is rejected at construction.
    """

    proposal_id: UUID
    decided_at: UtcDatetime
    approved: bool
    checks: tuple[CheckResult, ...]

    @model_validator(mode="after")
    def _approval_matches_checks(self) -> Self:
        all_passed = bool(self.checks) and all(c.passed for c in self.checks)
        if self.approved and not all_passed:
            raise ValueError("approved requires at least one check and all checks passed")
        if not self.approved and all_passed:
            raise ValueError("a rejection must name at least one failed check")
        return self


class OrderRequest(DomainModel):
    """Exactly what a broker adapter may submit. Only built from an approved decision."""

    client_order_id: str = Field(min_length=1, max_length=64)
    proposal_id: UUID
    symbol: Symbol
    side: Side
    quantity: PositiveDecimal
    limit_price: PositiveDecimal
    order_type: Literal["limit"] = "limit"
    time_in_force: Literal["day"] = "day"

    @classmethod
    def from_approved(cls, proposal: OrderProposal, decision: RiskDecision) -> OrderRequest:
        if decision.proposal_id != proposal.proposal_id:
            raise ValueError("risk decision is for a different proposal")
        if not decision.approved:
            raise ValueError("proposal was not approved by the risk engine")
        return cls(
            # Deterministic, so a retried submission is idempotent at the broker.
            client_order_id=str(proposal.proposal_id),
            proposal_id=proposal.proposal_id,
            symbol=proposal.symbol,
            side=proposal.side,
            quantity=proposal.quantity,
            limit_price=proposal.limit_price,
            order_type=proposal.order_type,
            time_in_force=proposal.time_in_force,
        )


class OrderStatus(StrEnum):
    """Broker-neutral order states. Adapters map broker-specific states onto these."""

    PENDING_NEW = "pending_new"
    ACCEPTED = "accepted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    PENDING_CANCEL = "pending_cancel"
    CANCELED = "canceled"
    REJECTED = "rejected"
    EXPIRED = "expired"

    @property
    def is_terminal(self) -> bool:
        return self in _TERMINAL


_TERMINAL = frozenset(
    {OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.REJECTED, OrderStatus.EXPIRED}
)


class OrderUpdate(DomainModel):
    """What the broker reported about one order at one moment."""

    client_order_id: str = Field(min_length=1, max_length=64)
    broker_order_id: str | None = Field(default=None, min_length=1, max_length=128)
    status: OrderStatus
    filled_quantity: NonNegativeDecimal
    average_fill_price: PositiveDecimal | None = None
    reported_at: UtcDatetime
    reason: ShortText | None = None

    @model_validator(mode="after")
    def _fill_price_iff_filled(self) -> Self:
        if self.filled_quantity > 0 and self.average_fill_price is None:
            raise ValueError("a filled quantity needs an average fill price")
        if self.filled_quantity == 0 and self.average_fill_price is not None:
            raise ValueError("average fill price without a filled quantity")
        return self


class Fill(DomainModel):
    """One execution reported by the broker."""

    fill_id: str = Field(min_length=1, max_length=128)
    client_order_id: str = Field(min_length=1, max_length=64)
    symbol: Symbol
    side: Side
    quantity: PositiveDecimal
    price: PositiveDecimal
    filled_at: UtcDatetime


class Position(DomainModel):
    """A holding as the broker reports it. Negative quantity means short."""

    symbol: Symbol
    quantity: Dec
    average_entry_price: NonNegativeDecimal
    as_of: UtcDatetime
