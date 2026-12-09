"""Deterministic strategies. They only propose; the risk engine decides (CLAUDE.md).

A strategy is pure: it reads values passed to it and returns at most one order
intent. It never talks to the broker, the database or the clock, and it never
imports AI code (import-linter enforces both).
"""

from tradeplat.strategy.momentum import (
    MOMENTUM,
    MomentumParams,
    MomentumView,
    SymbolIntent,
)
from tradeplat.strategy.spy_trend import (
    SPY_TREND,
    Intent,
    MarketView,
    TrendParams,
    decide,
)

__all__ = [
    "MOMENTUM",
    "SPY_TREND",
    "Intent",
    "MarketView",
    "MomentumParams",
    "MomentumView",
    "SymbolIntent",
    "TrendParams",
    "decide",
]
