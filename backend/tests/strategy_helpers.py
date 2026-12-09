"""Shared builders for the strategy tests."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from tradeplat.domain import DailyBar


def weekday_bars(symbol: str, before: date, count: int, close: str = "600.00") -> list[DailyBar]:
    """``count`` weekday bars ending the weekday before ``before``, all at ``close``."""
    bars: list[DailyBar] = []
    day = before - timedelta(days=1)
    while len(bars) < count:
        if day.weekday() < 5:
            bars.append(DailyBar(symbol=symbol, session_date=day, close=Decimal(close)))
        day -= timedelta(days=1)
    return sorted(bars, key=lambda b: b.session_date)
