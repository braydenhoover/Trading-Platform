"""The broker adapter interface. Paper only in Milestone 1.

An adapter turns broker responses into domain values and approved
``OrderRequest`` objects into broker orders. It never decides whether to trade:
only an order request built from an approved ``RiskDecision`` reaches it.

Error contract:
- ``OrderRejected``: the broker refused the order (it says it was not placed).
- Any other ``BrokerError`` from ``submit_order``: the outcome is unknown. The
  caller must look the order up by ``client_order_id`` before deciding anything.
  ``client_order_id`` is deterministic (the proposal id), so a retry can never
  create a second order.
- Read methods raise ``BrokerError`` on any failure or any unexpected value.
  Callers pass "missing" to the risk engine, which then rejects (fails closed).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Protocol

from tradeplat.domain.market import (
    AccountSnapshot,
    Asset,
    BrokerSnapshot,
    DailyBar,
    IntradayBar,
    MarketSession,
    Quote,
)
from tradeplat.domain.orders import OrderRequest, OrderUpdate


class BrokerError(Exception):
    """Any broker failure. Messages never contain credentials."""


class BrokerUnavailable(BrokerError):
    """Network failure, timeout, rate limit or server error. Outcome unknown."""


class BrokerAuthError(BrokerError):
    """The broker refused our credentials."""


class BrokerDataError(BrokerError):
    """The broker answered with something we do not understand or do not expect."""


class OrderRejected(BrokerError):
    """The broker refused the order. It may also mean a duplicate client_order_id,
    so callers still look the order up before treating it as never placed."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


class OrderNotCancelable(BrokerError):
    """The order is already in a final state, or the broker would not cancel it."""


class Broker(Protocol):
    # Audit actor for events about this broker, e.g. "broker:alpaca_paper".
    @property
    def actor(self) -> str: ...

    def get_account(self) -> AccountSnapshot: ...

    def get_broker_snapshot(self) -> BrokerSnapshot:
        """Positions, plus every order submitted today (New York date) and every open order."""
        ...

    def get_asset(self, symbol: str) -> Asset:
        """What the broker says ``symbol`` is (exchange, class, tradable), stamped now."""
        ...

    def get_quote(self, symbol: str) -> Quote: ...

    def get_daily_bars(self, symbol: str, *, start: date, end: date) -> tuple[DailyBar, ...]:
        """Completed daily bars with ``start <= session_date <= end``, oldest first."""
        ...

    def get_intraday_bars(
        self, symbol: str, *, minutes: int, start: datetime, end: datetime
    ) -> tuple[IntradayBar, ...]:
        """Bars of ``minutes`` length stamped within [start, end], oldest first."""
        ...

    def get_session(self, day: date) -> MarketSession | None:
        """Regular session for ``day``, or ``None`` if the market is closed that day."""
        ...

    def submit_order(self, request: OrderRequest) -> OrderUpdate: ...

    def get_order(self, client_order_id: str) -> OrderUpdate | None: ...

    def cancel_order(self, client_order_id: str) -> None: ...

    def cancel_all_orders(self) -> None: ...
