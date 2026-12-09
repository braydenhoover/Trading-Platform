"""Audit payloads written by the execution layer. Pure value objects."""

from __future__ import annotations

from datetime import date
from typing import Literal

from tradeplat.domain.orders import OrderRequest, OrderUpdate
from tradeplat.domain.types import Dec, DomainModel, PositiveDecimal, ShortText, Symbol


class OrderSubmitted(DomainModel):
    """What was sent and what came back."""

    request: OrderRequest
    update: OrderUpdate
    # True when the submit call failed but a lookup found the order at the broker.
    found_by_lookup: bool = False


class OrderSubmitFailed(DomainModel):
    request: OrderRequest
    # refused: the broker said no and has no such order.
    # not_found: the call failed and a lookup found no order.
    # unknown: the call failed and the lookup failed too; reconciliation decides.
    outcome: Literal["refused", "not_found", "unknown"]
    error: ShortText
    code: str | None = None


class EquityMark(DomainModel):
    """Broker-reported equity at the previous session's close, as seen on ``session_date``."""

    session_date: date
    previous_close_equity: PositiveDecimal


class RoundTripClosed(DomainModel):
    """A long position went back to zero. ``pnl`` = sell proceeds minus cost."""

    symbol: Symbol
    pnl: Dec
