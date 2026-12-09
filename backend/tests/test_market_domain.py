"""Phase 2: market and account snapshots keep bad data out at the boundary."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from tradeplat.domain import BrokerSnapshot, MarketSession, OrderActivity, Position, Quote

T = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)


def test_quote_midpoint_is_exact() -> None:
    q = Quote(
        symbol="AAPL", bid=Decimal("0.1"), ask=Decimal("0.2"), previous_close=Decimal("1"), as_of=T
    )
    assert q.midpoint == Decimal("0.15")


@pytest.mark.parametrize(
    "kw",
    [
        {"bid": Decimal("10.01"), "ask": Decimal("10.00")},  # crossed
        {"bid": 10.0},  # float
        {"bid": Decimal("0")},
        {"as_of": datetime(2026, 12, 9, 15, 0)},  # naive
    ],
)
def test_bad_quotes_rejected(kw: dict[str, Any]) -> None:
    fields: dict[str, Any] = {
        "symbol": "AAPL",
        "bid": Decimal("10"),
        "ask": Decimal("10.01"),
        "previous_close": Decimal("10"),
        "as_of": T,
    }
    with pytest.raises(ValidationError):
        Quote(**{**fields, **kw})


def _order(**kw: Any) -> OrderActivity:
    fields: dict[str, Any] = {
        "client_order_id": "a",
        "symbol": "AAPL",
        "side": "buy",
        "quantity": Decimal("10"),
        "limit_price": Decimal("100"),
        "submitted_at": T,
        "is_open": True,
    }
    return OrderActivity(**{**fields, **kw})


def test_remaining_quantity() -> None:
    assert _order(filled_quantity=Decimal("4")).remaining_quantity == Decimal("6")
    assert _order(is_open=False).remaining_quantity == Decimal("0")


def test_overfilled_order_rejected() -> None:
    with pytest.raises(ValidationError):
        _order(filled_quantity=Decimal("11"))


def test_duplicate_positions_or_orders_rejected() -> None:
    p = Position(symbol="AAPL", quantity=Decimal("1"), average_entry_price=Decimal("1"), as_of=T)
    with pytest.raises(ValidationError):
        BrokerSnapshot(positions=(p, p), orders=(), as_of=T)
    with pytest.raises(ValidationError):
        BrokerSnapshot(positions=(), orders=(_order(), _order()), as_of=T)


def test_session_must_open_before_close() -> None:
    with pytest.raises(ValidationError):
        MarketSession(session_date=date(2026, 12, 9), open_at=T, close_at=T, fetched_at=T)
