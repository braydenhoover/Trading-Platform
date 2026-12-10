"""Phase 2: the risk limits match the owner-approved RISK_POLICY exactly.

This test is the tripwire for change control (RISK_POLICY, D-026): changing any
limit makes it fail, so the PR must update this file, docs/RISK_POLICY.md and
docs/DECISIONS.md together. Loosening needs the owner's explicit approval.
"""

from __future__ import annotations

from datetime import time, timedelta
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from tradeplat.risk import PAPER_LIMITS, RiskLimits

EXPECTED: dict[str, Any] = {
    "allowed_exchanges": frozenset({"NYSE", "NASDAQ", "ARCA", "NYSEARCA", "AMEX", "BATS"}),
    "excluded_name_patterns": (
        r"\b-?\d+(\.\d+)?X\b",
        r"\bULTRA",
        r"\bBULL\b",
        r"\bBEAR\b",
        r"\bINVERSE\b",
        r"\bLEVERAGED?\b",
        r"\bSHORT\b(?![- ]TERM)",
        r"\bVIX\b",
        r"\bVOLATILITY\b",
        r"\bETNS?\b",
        r"\bNOTES?\b",
        r"\bDEBENTURES?\b",
        r"\bPREFERRED\b",
        r"\bWARRANTS?\b",
        r"\bRIGHTS?\b",
        r"\bUNITS?\b",
    ),
    "min_reference_price": Decimal("5.00"),
    "max_position_pct_equity": Decimal("0.20"),
    "max_position_notional": Decimal("20000"),
    "max_gross_exposure_pct_equity": Decimal("0.90"),
    "max_open_positions": 10,
    "cash_sweep_symbol": "SGOV",
    "cash_sweep_max_position_pct_equity": Decimal("0.35"),
    "cash_sweep_max_position_notional": Decimal("35000"),
    "max_order_pct_equity": Decimal("0.05"),
    "max_order_notional": Decimal("5000"),
    "max_shares_per_order": Decimal("1000"),
    "price_collar_pct": Decimal("0.01"),
    "previous_close_band_pct": Decimal("0.10"),
    "earliest_entry_et": time(9, 35),
    "latest_entry_et": time(15, 55),
    "session_open_buffer": timedelta(minutes=5),
    "session_close_buffer": timedelta(minutes=5),
    "max_orders_per_day": 60,
    "max_orders_per_symbol_per_day": 8,
    "max_open_orders": 10,
    "duplicate_window": timedelta(seconds=60),
    "daily_loss_pct": Decimal("0.04"),
    "weekly_loss_pct": Decimal("0.08"),
    "max_drawdown_pct": Decimal("0.15"),
    "max_consecutive_losing_round_trips": 8,
    "max_consecutive_submit_failures": 3,
    "max_quote_age": timedelta(seconds=5),
    "max_asset_age": timedelta(seconds=60),
    "max_account_age": timedelta(seconds=60),
    "max_positions_age": timedelta(seconds=60),
    "max_reconciliation_age": timedelta(minutes=5),
    "max_clock_skew": timedelta(seconds=2),
}


def test_paper_limits_match_risk_policy() -> None:
    assert PAPER_LIMITS.model_dump() == EXPECTED


def test_every_limit_is_pinned() -> None:
    assert set(RiskLimits.model_fields) == set(EXPECTED)


def test_limits_are_immutable() -> None:
    with pytest.raises(ValidationError):
        PAPER_LIMITS.max_order_notional = Decimal("1000000")


def test_limits_reject_floats() -> None:
    with pytest.raises(ValidationError):
        RiskLimits(**{**EXPECTED, "max_order_notional": 2000.0})


def test_cash_sweep_needs_a_symbol_and_both_caps() -> None:
    with pytest.raises(ValidationError, match="needs both caps"):
        RiskLimits(**{**EXPECTED, "cash_sweep_max_position_notional": None})
    with pytest.raises(ValidationError, match="without a cash sweep symbol"):
        RiskLimits(**{**EXPECTED, "cash_sweep_symbol": None})


def test_only_sgov_gets_the_higher_cap() -> None:
    equity = Decimal("100000")
    assert PAPER_LIMITS.position_cap("SGOV", equity) == Decimal("35000")
    assert PAPER_LIMITS.position_cap("SPY", equity) == Decimal("20000")
