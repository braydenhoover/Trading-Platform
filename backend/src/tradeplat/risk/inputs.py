"""Everything the risk engine needs besides the proposal and the clock.

Every field is optional on purpose: the caller passes what it has, and the engine
rejects (fails closed) when a check needs something that is missing.
"""

from __future__ import annotations

from pydantic import Field

from tradeplat.domain.market import (
    AccountSnapshot,
    Asset,
    BrokerSnapshot,
    MarketSession,
    Quote,
)
from tradeplat.domain.types import DomainModel, PositiveDecimal, UtcDatetime


class RiskState(DomainModel):
    """The platform's own state: kill switch, loss-limit baselines, failure counters."""

    kill_switch_set: bool
    last_reconciliation_passed_at: UtcDatetime | None
    start_of_day_equity: PositiveDecimal | None
    start_of_week_equity: PositiveDecimal | None
    # Highest end-of-day equity since the account started.
    peak_end_of_day_equity: PositiveDecimal | None
    consecutive_losing_round_trips: int = Field(ge=0)
    consecutive_submit_failures: int = Field(ge=0)


class RiskInputs(DomainModel):
    account: AccountSnapshot | None = None
    broker: BrokerSnapshot | None = None
    quote: Quote | None = None
    asset: Asset | None = None
    session: MarketSession | None = None
    state: RiskState | None = None
