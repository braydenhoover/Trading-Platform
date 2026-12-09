"""Runs a deterministic strategy once and sends its intent through the pipeline.

The strategy only proposes. Every intent becomes an ``OrderProposal`` that goes
through ``handle_proposal``: risk engine, audit trail, then the broker. The runner
adds no trading power of its own; it only decides when it is worth asking.

It stays quiet (no broker reads, no proposal) while the kill switch is set or
reconciliation is stale, so a disarmed worker does not fill the audit trail with
rejections. After a rejection it waits ``cooldown`` before proposing again.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal
from uuid import uuid4

from tradeplat.brokers.base import Broker, BrokerError
from tradeplat.domain.orders import OrderProposal
from tradeplat.execution.kill_switch import read_status
from tradeplat.execution.ledger import Ledger
from tradeplat.execution.pipeline import PipelineResult, handle_proposal
from tradeplat.execution.state import MARKET_TZ, build_risk_state
from tradeplat.logging import get_logger
from tradeplat.risk.limits import PAPER_LIMITS, RiskLimits
from tradeplat.strategy.spy_trend import SPY_TREND, MarketView, TrendParams, decide

log = get_logger(__name__)

BAR_LOOKBACK = timedelta(days=45)  # calendar days: comfortably more than 20 sessions

Skip = Literal["kill_switch_set", "reconciliation_stale", "cooldown", "data_unavailable", "hold"]


@dataclass
class StrategyRunner:
    params: TrendParams = field(default_factory=TrendParams)
    cooldown: timedelta = timedelta(minutes=15)
    limits: RiskLimits = PAPER_LIMITS
    last_rejected_at: datetime | None = None

    def run_once(
        self, ledger: Ledger, broker: Broker, *, clock: Callable[[], datetime]
    ) -> PipelineResult | Skip:
        now = clock()
        if read_status(ledger).is_set:
            return "kill_switch_set"
        passed = build_risk_state(ledger, now=now).last_reconciliation_passed_at
        if passed is None or now - passed > self.limits.max_reconciliation_age:
            return "reconciliation_stale"
        if self.last_rejected_at is not None and now - self.last_rejected_at < self.cooldown:
            return "cooldown"

        symbol = self.params.symbol
        today = now.astimezone(MARKET_TZ).date()
        try:
            session = broker.get_session(today)
            if session is None:
                return "hold"
            bars = broker.get_daily_bars(
                symbol, start=today - BAR_LOOKBACK, end=today - timedelta(days=1)
            )
            account = broker.get_account()
            snapshot = broker.get_broker_snapshot()
            quote = broker.get_quote(symbol)
        except BrokerError as e:
            log.warning("strategy.data_unavailable", error=f"{type(e).__name__}: {e}")
            return "data_unavailable"

        view = MarketView(
            now=clock(),  # after the reads, so quote age is judged honestly
            session=session,
            quote=quote,
            bars=bars,
            account=account,
            snapshot=snapshot,
        )
        intent = decide(view, self.params)
        if intent is None:
            return "hold"
        proposal = OrderProposal(
            proposal_id=uuid4(),
            proposed_by=SPY_TREND,
            created_at=clock(),
            symbol=symbol,
            side=intent.side,
            quantity=intent.quantity,
            limit_price=intent.limit_price,
            rationale=intent.rationale,
        )
        result = handle_proposal(ledger, broker, proposal, clock=clock, limits=self.limits)
        if result.outcome == "rejected":
            self.last_rejected_at = clock()
        log.info(
            "strategy.proposed",
            proposal_id=str(proposal.proposal_id),
            side=intent.side.value,
            outcome=result.outcome,
        )
        return result
