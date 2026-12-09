"""P1-1: the domain model keeps floats, bad timestamps and unapproved orders out."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from tradeplat.domain import (
    CheckResult,
    Fill,
    OrderProposal,
    OrderRequest,
    OrderStatus,
    OrderUpdate,
    Position,
    RiskDecision,
    Side,
)

T0 = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
PID = UUID("00000000-0000-4000-8000-000000000001")


def proposal(**overrides: Any) -> OrderProposal:
    fields: dict[str, Any] = {
        "proposal_id": PID,
        "proposed_by": "operator",
        "created_at": T0,
        "symbol": "AAPL",
        "side": "buy",
        "quantity": Decimal("10"),
        "limit_price": Decimal("187.25"),
    }
    fields.update(overrides)
    return OrderProposal(**fields)


def approved(proposal_id: UUID = PID) -> RiskDecision:
    return RiskDecision(
        proposal_id=proposal_id,
        decided_at=T0,
        approved=True,
        checks=(CheckResult(name="limit_order_only", passed=True),),
    )


# ---------- money and quantities ----------


def test_valid_proposal_keeps_exact_decimals() -> None:
    p = proposal(quantity="0.1", limit_price="0.2")
    assert p.quantity + p.limit_price == Decimal("0.3")
    assert p.side is Side.BUY
    assert (p.order_type, p.time_in_force) == ("limit", "day")


@pytest.mark.parametrize("field", ["quantity", "limit_price"])
@pytest.mark.parametrize("value", [10.0, 0.1, True])
def test_floats_and_bools_are_rejected(field: str, value: object) -> None:
    with pytest.raises(ValidationError, match="floats are not allowed"):
        proposal(**{field: value})


@pytest.mark.parametrize("field", ["quantity", "limit_price"])
@pytest.mark.parametrize("value", ["0", "-1", "NaN", "Infinity", "-Infinity", "sNaN", "abc"])
def test_non_positive_or_non_finite_is_rejected(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        proposal(**{field: Decimal(value) if value != "abc" else value})


def test_float_rejected_in_every_money_field() -> None:
    fill: dict[str, Any] = {
        "fill_id": "f1",
        "client_order_id": "c1",
        "symbol": "AAPL",
        "side": "buy",
        "quantity": Decimal(1),
        "price": 1.5,
        "filled_at": T0,
    }
    with pytest.raises(ValidationError, match="floats are not allowed"):
        Fill.model_validate(fill)
    position: dict[str, Any] = {
        "symbol": "AAPL",
        "quantity": 1.0,
        "average_entry_price": Decimal(1),
        "as_of": T0,
    }
    with pytest.raises(ValidationError, match="floats are not allowed"):
        Position.model_validate(position)


def test_json_round_trip_is_exact() -> None:
    p = proposal(quantity=Decimal("1.000000001"), limit_price=Decimal("0.0001"))
    dumped = p.model_dump(mode="json")
    assert dumped["quantity"] == "1.000000001"
    assert dumped["limit_price"] == "0.0001"
    assert OrderProposal.model_validate(dumped) == p
    assert OrderProposal.model_validate_json(p.model_dump_json()) == p


def test_json_number_floats_are_rejected() -> None:
    raw = proposal().model_dump_json().replace('"187.25"', "187.25")
    with pytest.raises(ValidationError, match="floats are not allowed"):
        OrderProposal.model_validate_json(raw)


# ---------- shape and identity ----------


@pytest.mark.parametrize("symbol", ["AAPL", "BRK.B", "F", "SPY"])
def test_symbols_accepted(symbol: str) -> None:
    assert proposal(symbol=symbol).symbol == symbol


@pytest.mark.parametrize("symbol", ["", "aapl", "AAPL ", "1ABC", "TOOLONGSYMBOL1", "A/B", "A..B"])
def test_malformed_symbols_rejected(symbol: str) -> None:
    with pytest.raises(ValidationError):
        proposal(symbol=symbol)


@pytest.mark.parametrize("actor", ["operator", "strategy:mean_rev", "broker:alpaca_paper"])
def test_actors_accepted(actor: str) -> None:
    assert proposal(proposed_by=actor).proposed_by == actor


@pytest.mark.parametrize("actor", ["", "Operator", "a b", "strategy:", ":x", "x" * 101])
def test_malformed_actors_rejected(actor: str) -> None:
    with pytest.raises(ValidationError):
        proposal(proposed_by=actor)


@pytest.mark.parametrize(
    "overrides",
    [{"order_type": "market"}, {"time_in_force": "gtc"}, {"side": "short"}, {"extra": 1}],
)
def test_only_limit_day_orders_and_no_unknown_fields(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        proposal(**overrides)


def test_models_are_frozen() -> None:
    p = proposal()
    with pytest.raises(ValidationError):
        p.quantity = Decimal(1)


# ---------- timestamps ----------


def test_naive_timestamp_rejected() -> None:
    with pytest.raises(ValidationError):
        proposal(created_at=datetime(2026, 12, 9, 15, 0))


def test_timestamps_normalised_to_utc() -> None:
    eastern = timezone(timedelta(hours=-5))
    p = proposal(created_at=datetime(2026, 12, 9, 10, 0, tzinfo=eastern))
    assert p.created_at == T0
    assert p.created_at.utcoffset() == timedelta(0)


# ---------- risk decision fails closed ----------


def test_approval_needs_at_least_one_check() -> None:
    with pytest.raises(ValidationError, match="at least one check"):
        RiskDecision(proposal_id=PID, decided_at=T0, approved=True, checks=())


def test_approval_needs_every_check_passed() -> None:
    checks = (CheckResult(name="a", passed=True), CheckResult(name="b", passed=False))
    with pytest.raises(ValidationError, match="all checks passed"):
        RiskDecision(proposal_id=PID, decided_at=T0, approved=True, checks=checks)


def test_rejection_must_name_a_failed_check() -> None:
    with pytest.raises(ValidationError, match="failed check"):
        RiskDecision(
            proposal_id=PID,
            decided_at=T0,
            approved=False,
            checks=(CheckResult(name="a", passed=True),),
        )


def test_rejection_with_no_checks_is_allowed() -> None:
    """Fail closed: missing input can be rejected before any check runs."""
    d = RiskDecision(proposal_id=PID, decided_at=T0, approved=False, checks=())
    assert not d.approved


# ---------- order request only from an approved decision ----------


def test_order_request_from_approved_decision() -> None:
    p = proposal()
    req = OrderRequest.from_approved(p, approved())
    assert req.client_order_id == str(p.proposal_id)
    assert (req.symbol, req.side, req.quantity, req.limit_price) == (
        p.symbol,
        p.side,
        p.quantity,
        p.limit_price,
    )
    # Deterministic: the same approval always yields the same broker request.
    assert OrderRequest.from_approved(p, approved()) == req


def test_order_request_refuses_rejected_decision() -> None:
    rejected = RiskDecision(
        proposal_id=PID,
        decided_at=T0,
        approved=False,
        checks=(CheckResult(name="kill_switch_off", passed=False, detail="kill switch is set"),),
    )
    with pytest.raises(ValueError, match="not approved"):
        OrderRequest.from_approved(proposal(), rejected)


def test_order_request_refuses_decision_for_another_proposal() -> None:
    with pytest.raises(ValueError, match="different proposal"):
        OrderRequest.from_approved(proposal(), approved(uuid4()))


# ---------- broker reports ----------


def test_order_update_fill_price_consistency() -> None:
    ok = OrderUpdate(
        client_order_id="c1",
        status=OrderStatus.PARTIALLY_FILLED,
        filled_quantity=Decimal(3),
        average_fill_price=Decimal("187.20"),
        reported_at=T0,
    )
    assert ok.status is OrderStatus.PARTIALLY_FILLED
    with pytest.raises(ValidationError, match="needs an average fill price"):
        OrderUpdate(
            client_order_id="c1",
            status=OrderStatus.FILLED,
            filled_quantity=Decimal(3),
            reported_at=T0,
        )
    with pytest.raises(ValidationError, match="without a filled quantity"):
        OrderUpdate(
            client_order_id="c1",
            status=OrderStatus.ACCEPTED,
            filled_quantity=Decimal(0),
            average_fill_price=Decimal(1),
            reported_at=T0,
        )


def test_terminal_statuses() -> None:
    terminal = {s for s in OrderStatus if s.is_terminal}
    assert terminal == {
        OrderStatus.FILLED,
        OrderStatus.CANCELED,
        OrderStatus.REJECTED,
        OrderStatus.EXPIRED,
    }


def test_position_may_be_short_or_flat() -> None:
    assert Position(
        symbol="AAPL", quantity=Decimal(-5), average_entry_price=Decimal(10), as_of=T0
    ).quantity == Decimal(-5)
    assert Position(
        symbol="AAPL", quantity=Decimal(0), average_entry_price=Decimal(0), as_of=T0
    ).quantity == Decimal(0)
