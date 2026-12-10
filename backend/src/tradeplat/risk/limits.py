"""Risk limits: the versioned config for the risk engine (RISK_POLICY, D-026).

These values are the owner-approved paper-trading defaults in docs/RISK_POLICY.md.
They are code, not runtime settings: they change only by a reviewed PR, and
loosening any of them needs the owner's explicit approval on that PR.
``tests/test_risk_limits.py`` pins every value so a change shows up as a failing test.
"""

from __future__ import annotations

from datetime import time, timedelta
from decimal import Decimal
from typing import Self

from pydantic import Field, model_validator

from tradeplat.domain.types import DomainModel, PositiveDecimal, Symbol


class RiskLimits(DomainModel):
    # Instrument universe (D-058): any active, tradable US stock or ETF listed on
    # one of these exchanges (Alpaca asset ``exchange`` codes), whose name matches
    # none of the excluded patterns (leveraged/inverse funds, warrants, rights,
    # units, preferreds, notes, ETNs, volatility products). Patterns are matched
    # case-insensitively against the broker's asset name.
    allowed_exchanges: frozenset[str]
    excluded_name_patterns: tuple[str, ...]
    min_reference_price: PositiveDecimal

    # Position and exposure
    max_position_pct_equity: PositiveDecimal
    max_position_notional: PositiveDecimal
    max_gross_exposure_pct_equity: PositiveDecimal
    max_open_positions: int = Field(gt=0)
    # One cash-sweep symbol (a Treasury bill ETF) may have its own position cap (D-057).
    cash_sweep_symbol: Symbol | None = None
    cash_sweep_max_position_pct_equity: PositiveDecimal | None = None
    cash_sweep_max_position_notional: PositiveDecimal | None = None

    # Orders
    max_order_pct_equity: PositiveDecimal
    max_order_notional: PositiveDecimal
    max_shares_per_order: PositiveDecimal
    price_collar_pct: PositiveDecimal
    previous_close_band_pct: PositiveDecimal
    earliest_entry_et: time
    latest_entry_et: time
    session_open_buffer: timedelta
    session_close_buffer: timedelta
    max_orders_per_day: int = Field(gt=0)
    max_orders_per_symbol_per_day: int = Field(gt=0)
    max_open_orders: int = Field(gt=0)
    duplicate_window: timedelta

    # Loss limits (each sets the kill switch)
    daily_loss_pct: PositiveDecimal
    weekly_loss_pct: PositiveDecimal
    max_drawdown_pct: PositiveDecimal
    max_consecutive_losing_round_trips: int = Field(gt=0)
    max_consecutive_submit_failures: int = Field(gt=0)

    # Data freshness
    max_quote_age: timedelta
    max_asset_age: timedelta
    max_account_age: timedelta
    max_positions_age: timedelta
    max_reconciliation_age: timedelta
    # Tolerance for an input stamped slightly in the future (clock skew).
    # Anything further ahead is treated as bad data and rejected.
    max_clock_skew: timedelta

    @model_validator(mode="after")
    def _sweep_is_complete(self) -> Self:
        caps = (self.cash_sweep_max_position_pct_equity, self.cash_sweep_max_position_notional)
        if self.cash_sweep_symbol is None:
            if any(c is not None for c in caps):
                raise ValueError("cash sweep caps set without a cash sweep symbol")
        elif any(c is None for c in caps):
            raise ValueError("cash sweep symbol needs both caps")
        return self

    def position_cap(self, symbol: str, equity: Decimal) -> Decimal:
        """Largest position allowed in ``symbol``, in dollars."""
        pct, notional = (
            self.cash_sweep_max_position_pct_equity,
            self.cash_sweep_max_position_notional,
        )
        if symbol == self.cash_sweep_symbol and pct is not None and notional is not None:
            return min(equity * pct, notional)
        return min(equity * self.max_position_pct_equity, self.max_position_notional)


PAPER_LIMITS = RiskLimits(
    # NYSE, Nasdaq, NYSE Arca (Alpaca sends ARCA or NYSEARCA), NYSE American (AMEX),
    # Cboe BZX (BATS). Not OTC, not TXSE.
    allowed_exchanges=frozenset({"NYSE", "NASDAQ", "ARCA", "NYSEARCA", "AMEX", "BATS"}),
    excluded_name_patterns=(
        r"\b-?\d+(\.\d+)?X\b",  # 2X, 3X, -1X, 1.5x
        r"\bULTRA",  # ProShares Ultra, UltraPro, UltraShort
        r"\bBULL\b",
        r"\bBEAR\b",
        r"\bINVERSE\b",
        r"\bLEVERAGED?\b",
        r"\bSHORT\b(?![- ]TERM)",  # "Short QQQ", but not "Short-Term Treasury"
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
    min_reference_price=Decimal("5.00"),
    max_position_pct_equity=Decimal("0.20"),
    max_position_notional=Decimal("20000"),
    max_gross_exposure_pct_equity=Decimal("0.90"),
    max_open_positions=10,
    cash_sweep_symbol="SGOV",
    cash_sweep_max_position_pct_equity=Decimal("0.35"),
    cash_sweep_max_position_notional=Decimal("35000"),
    max_order_pct_equity=Decimal("0.05"),
    max_order_notional=Decimal("5000"),
    max_shares_per_order=Decimal("1000"),
    price_collar_pct=Decimal("0.01"),
    previous_close_band_pct=Decimal("0.10"),
    earliest_entry_et=time(9, 35),
    latest_entry_et=time(15, 55),
    session_open_buffer=timedelta(minutes=5),
    session_close_buffer=timedelta(minutes=5),
    max_orders_per_day=60,
    max_orders_per_symbol_per_day=8,
    max_open_orders=10,
    duplicate_window=timedelta(seconds=60),
    daily_loss_pct=Decimal("0.04"),
    weekly_loss_pct=Decimal("0.08"),
    max_drawdown_pct=Decimal("0.15"),
    max_consecutive_losing_round_trips=8,
    max_consecutive_submit_failures=3,
    max_quote_age=timedelta(seconds=5),
    max_asset_age=timedelta(seconds=60),
    max_account_age=timedelta(seconds=60),
    max_positions_age=timedelta(seconds=60),
    max_reconciliation_age=timedelta(minutes=5),
    max_clock_skew=timedelta(seconds=2),
)
