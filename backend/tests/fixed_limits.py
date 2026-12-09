"""Fixed risk limits for logic tests: the original M1 values (RISK_POLICY before D-054).

Tests of boundaries and portfolio caps use these, so they test logic and do not
move when RISK_POLICY does. ``test_risk_limits.py`` pins the live values.
"""

from __future__ import annotations

from decimal import Decimal

from tradeplat.risk.limits import PAPER_LIMITS

FIXED_LIMITS = PAPER_LIMITS.model_copy(
    update={
        "max_position_pct_equity": Decimal("0.10"),
        "max_position_notional": Decimal("10000"),
        "max_gross_exposure_pct_equity": Decimal("0.50"),
        "max_open_positions": 8,
        "max_order_pct_equity": Decimal("0.02"),
        "max_order_notional": Decimal("2000"),
        "max_shares_per_order": Decimal("500"),
        "max_orders_per_day": 20,
        "max_orders_per_symbol_per_day": 4,
        "max_open_orders": 5,
        "daily_loss_pct": Decimal("0.02"),
        "weekly_loss_pct": Decimal("0.05"),
        "max_drawdown_pct": Decimal("0.10"),
        "max_consecutive_losing_round_trips": 5,
    }
)
