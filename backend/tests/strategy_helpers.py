"""Shared builders for the strategy tests."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

from tradeplat.domain import DailyBar, IntradayBar


def weekday_bars(symbol: str, before: date, count: int, close: str = "600.00") -> list[DailyBar]:
    """``count`` weekday bars ending the weekday before ``before``, all at ``close``."""
    bars: list[DailyBar] = []
    day = before - timedelta(days=1)
    while len(bars) < count:
        if day.weekday() < 5:
            bars.append(DailyBar(symbol=symbol, session_date=day, close=Decimal(close)))
        day -= timedelta(days=1)
    return sorted(bars, key=lambda b: b.session_date)


def five_minute_bars(symbol: str, open_at: datetime, closes: list[str]) -> list[IntradayBar]:
    """Consecutive 5-minute bars stamped from ``open_at`` with the given closes."""
    return [
        IntradayBar(symbol=symbol, stamped_at=open_at + timedelta(minutes=5 * i), close=Decimal(c))
        for i, c in enumerate(closes)
    ]


def rising(n: int = 18, start: str = "100.00", step: str = "0.20") -> list[str]:
    return [str(Decimal(start) + Decimal(step) * i) for i in range(n)]


def falling(n: int = 18, start: str = "100.00", step: str = "0.20") -> list[str]:
    return [str(Decimal(start) - Decimal(step) * i) for i in range(n)]
