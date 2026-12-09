"""P1-3 (unit): audit events carry domain models as exact, float-free JSON."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tradeplat.domain import AuditEvent, AuditEventType, OrderProposal, Side

T0 = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)


def _event(**overrides: Any) -> AuditEvent:
    fields: dict[str, Any] = {
        "event_type": AuditEventType.PROPOSAL_RECEIVED,
        "actor": "operator",
        "correlation_id": uuid4(),
        "occurred_at": T0,
        "payload": {"note": "hello"},
    }
    fields.update(overrides)
    return AuditEvent(**fields)


def test_of_dumps_decimals_as_strings() -> None:
    p = OrderProposal(
        proposal_id=uuid4(),
        proposed_by="operator",
        created_at=T0,
        symbol="AAPL",
        side=Side.BUY,
        quantity=Decimal("10"),
        limit_price=Decimal("187.25"),
    )
    e = AuditEvent.of(
        event_type=AuditEventType.PROPOSAL_RECEIVED,
        actor=p.proposed_by,
        correlation_id=p.proposal_id,
        occurred_at=T0,
        subject=p,
    )
    assert e.payload["quantity"] == "10"
    assert e.payload["limit_price"] == "187.25"
    assert OrderProposal.model_validate(e.payload) == p


@pytest.mark.parametrize(
    "payload",
    [
        {"price": 1.5},
        {"order": {"qty": 0.1}},
        {"fills": [{"price": "1"}, {"price": 2.0}]},
    ],
)
def test_floats_anywhere_in_payload_are_rejected(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="is a float"):
        _event(payload=payload)


def test_ints_strings_bools_nulls_are_fine() -> None:
    e = _event(payload={"n": 1, "s": "x", "b": True, "z": None, "l": [1, "2"]})
    assert e.payload["n"] == 1


def test_unknown_event_type_rejected() -> None:
    with pytest.raises(ValidationError):
        _event(event_type="order.deleted")


def test_event_ids_are_unique_by_default() -> None:
    assert _event().event_id != _event().event_id


def test_naive_occurred_at_rejected() -> None:
    with pytest.raises(ValidationError):
        _event(occurred_at=datetime(2026, 12, 9))
