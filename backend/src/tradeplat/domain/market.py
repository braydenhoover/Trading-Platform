"""Market and account snapshots: the inputs the risk engine judges a proposal against.

Pure value objects. Every snapshot carries the time it describes (``as_of``) so the
risk engine can reject stale data. Broker adapters (Phase 3) build these from broker
responses; which broker fields map onto them is verified there, not assumed here.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Self

from pydantic import Field, model_validator

from tradeplat.domain.orders import Position
from tradeplat.domain.types import (
    Dec,
    DomainModel,
    NonNegativeDecimal,
    PositiveDecimal,
    Side,
    Symbol,
    UtcDatetime,
)


class Quote(DomainModel):
    """Latest top-of-book quote for one symbol, plus the previous session's close."""

    symbol: Symbol
    bid: PositiveDecimal
    ask: PositiveDecimal
    previous_close: PositiveDecimal
    as_of: UtcDatetime

    @model_validator(mode="after")
    def _not_crossed(self) -> Self:
        if self.ask < self.bid:
            raise ValueError("crossed quote: ask is below bid")
        return self

    @property
    def midpoint(self) -> Decimal:
        return (self.bid + self.ask) / 2


class AccountSnapshot(DomainModel):
    """Broker-reported account values at one moment.

    ``settled_cash`` is cash that can pay for a buy without margin.
    ``long_market_value`` is the market value of all long positions.
    ``previous_close_equity`` is equity at the previous session's close, the
    baseline for the daily loss limit. ``None`` if the broker did not report it.
    """

    equity: Dec
    settled_cash: Dec
    long_market_value: NonNegativeDecimal
    previous_close_equity: PositiveDecimal | None = None
    as_of: UtcDatetime


class OrderActivity(DomainModel):
    """One order as the broker reports it: submitted today, or still open."""

    client_order_id: str = Field(min_length=1, max_length=64)
    symbol: Symbol
    side: Side
    quantity: PositiveDecimal
    filled_quantity: NonNegativeDecimal = Field(default_factory=lambda: Decimal(0))
    limit_price: PositiveDecimal
    submitted_at: UtcDatetime
    is_open: bool

    @model_validator(mode="after")
    def _fill_within_quantity(self) -> Self:
        if self.filled_quantity > self.quantity:
            raise ValueError("filled quantity exceeds order quantity")
        return self

    @property
    def remaining_quantity(self) -> Decimal:
        return self.quantity - self.filled_quantity if self.is_open else Decimal(0)


class BrokerSnapshot(DomainModel):
    """Positions and recent orders, read from the broker together at ``as_of``."""

    positions: tuple[Position, ...]
    # Every order submitted today (any status) plus any order still open.
    orders: tuple[OrderActivity, ...]
    as_of: UtcDatetime

    @model_validator(mode="after")
    def _unique(self) -> Self:
        symbols = [p.symbol for p in self.positions]
        if len(symbols) != len(set(symbols)):
            raise ValueError("duplicate symbol in positions")
        ids = [o.client_order_id for o in self.orders]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate client_order_id in orders")
        return self

    def position_quantity(self, symbol: str) -> Decimal:
        for p in self.positions:
            if p.symbol == symbol:
                return p.quantity
        return Decimal(0)


class Asset(DomainModel):
    """What the broker says a symbol is: its exchange, class and whether it trades.

    Values are kept as the broker sends them; the risk engine decides what is
    allowed (RISK_POLICY, Instrument universe), so this model only checks shape.
    """

    symbol: Symbol
    name: str = Field(min_length=1, max_length=500)
    asset_class: str = Field(max_length=50)
    exchange: str = Field(max_length=50)
    status: str = Field(max_length=50)
    tradable: bool
    as_of: UtcDatetime


class MarketSession(DomainModel):
    """Today's regular session as the broker's calendar reports it."""

    session_date: date
    open_at: UtcDatetime
    close_at: UtcDatetime
    fetched_at: UtcDatetime

    @model_validator(mode="after")
    def _open_before_close(self) -> Self:
        if self.close_at <= self.open_at:
            raise ValueError("session closes before it opens")
        return self


class DailyBar(DomainModel):
    """One completed regular-session day for a symbol: its New York date and closing price."""

    symbol: Symbol
    session_date: date
    close: PositiveDecimal


class IntradayBar(DomainModel):
    """One intraday bar (for example 5 minutes) for a symbol: its timestamp and closing price.

    ``stamped_at`` is the broker's bar timestamp. Whether that marks the start or
    the end of the interval is a broker detail; callers treat a bar as complete
    only once a full interval has passed after ``stamped_at``, which is safe
    either way (D-053).
    """

    symbol: Symbol
    stamped_at: UtcDatetime
    close: PositiveDecimal
