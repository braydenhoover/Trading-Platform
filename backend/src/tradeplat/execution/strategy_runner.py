"""Runs a deterministic strategy once and sends its intent through the pipeline.

A strategy only proposes. Every intent becomes an ``OrderProposal`` that goes
through ``handle_proposal``: risk engine, audit trail, then the broker. The runner
adds no trading power of its own; it only decides when it is worth asking.

It stays quiet (no broker reads, no proposal) while the kill switch is set or
reconciliation is stale, so a disarmed worker does not fill the audit trail with
rejections. After a rejection it holds that symbol back for ``cooldown``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from tradeplat.brokers.base import Broker, BrokerError
from tradeplat.domain.market import Quote
from tradeplat.domain.orders import OrderProposal
from tradeplat.domain.types import Side
from tradeplat.execution.kill_switch import read_status
from tradeplat.execution.ledger import Ledger
from tradeplat.execution.pipeline import PipelineResult, handle_proposal
from tradeplat.execution.state import MARKET_TZ, build_risk_state
from tradeplat.logging import get_logger
from tradeplat.risk.limits import PAPER_LIMITS, RiskLimits
from tradeplat.strategy import cash_sweep, core_hold, momentum, spy_trend
from tradeplat.strategy.cash_sweep import SWEEP_SYMBOL, SweepParams, SweepView
from tradeplat.strategy.core_hold import CORE_WEIGHTS, CoreParams, CoreView
from tradeplat.strategy.momentum import MOMENTUM, MomentumParams, MomentumView, SymbolIntent
from tradeplat.strategy.spy_trend import SPY_TREND, MarketView, TrendParams

log = get_logger(__name__)

BAR_LOOKBACK = timedelta(days=45)  # calendar days: comfortably more than 20 sessions

Skip = Literal["kill_switch_set", "reconciliation_stale", "cooldown", "data_unavailable", "hold"]


@dataclass
class StrategyRunner:
    """Gates, proposing and cooldowns. Subclasses read inputs and ask their strategy."""

    name: str = ""
    cooldown: timedelta = timedelta(minutes=15)
    limits: RiskLimits = PAPER_LIMITS
    rejected_at: dict[str, datetime] = field(default_factory=dict)

    def paused(self, now: datetime) -> frozenset[str]:
        return frozenset(s for s, t in self.rejected_at.items() if now - t < self.cooldown)

    def _intent(
        self, broker: Broker, *, now: datetime, clock: Callable[[], datetime]
    ) -> SymbolIntent | Skip:
        raise NotImplementedError

    def run_once(
        self, ledger: Ledger, broker: Broker, *, clock: Callable[[], datetime]
    ) -> PipelineResult | Skip:
        now = clock()
        if read_status(ledger).is_set:
            return "kill_switch_set"
        passed = build_risk_state(ledger, now=now).last_reconciliation_passed_at
        if passed is None or now - passed > self.limits.max_reconciliation_age:
            return "reconciliation_stale"
        try:
            chosen = self._intent(broker, now=now, clock=clock)
        except BrokerError as e:
            log.warning("strategy.data_unavailable", error=f"{type(e).__name__}: {e}")
            return "data_unavailable"
        if isinstance(chosen, str):
            return chosen
        symbol, intent = chosen.symbol, chosen.intent
        proposal = OrderProposal(
            proposal_id=uuid4(),
            proposed_by=chosen.proposed_by or self.name,
            created_at=clock(),
            symbol=symbol,
            side=intent.side,
            quantity=intent.quantity,
            limit_price=intent.limit_price,
            rationale=intent.rationale,
        )
        result = handle_proposal(ledger, broker, proposal, clock=clock, limits=self.limits)
        if result.outcome == "rejected":
            self.rejected_at[symbol] = clock()
        log.info(
            "strategy.proposed",
            proposal_id=str(proposal.proposal_id),
            symbol=symbol,
            proposed_by=proposal.proposed_by,
            side=intent.side.value,
            outcome=result.outcome,
        )
        return result


@dataclass
class SpyTrendRunner(StrategyRunner):
    name: str = SPY_TREND
    params: TrendParams = field(default_factory=TrendParams)

    def _intent(
        self, broker: Broker, *, now: datetime, clock: Callable[[], datetime]
    ) -> SymbolIntent | Skip:
        symbol = self.params.symbol
        if symbol in self.paused(now):
            return "cooldown"
        today = now.astimezone(MARKET_TZ).date()
        session = broker.get_session(today)
        if session is None:
            return "hold"
        bars = broker.get_daily_bars(
            symbol, start=today - BAR_LOOKBACK, end=today - timedelta(days=1)
        )
        account = broker.get_account()
        snapshot = broker.get_broker_snapshot()
        quote = broker.get_quote(symbol)
        view = MarketView(
            now=clock(),  # after the reads, so quote age is judged honestly
            session=session,
            quote=quote,
            bars=bars,
            account=account,
            snapshot=snapshot,
        )
        intent = spy_trend.decide(view, self.params)
        return "hold" if intent is None else SymbolIntent(symbol, intent)


def momentum_params(limits: RiskLimits) -> MomentumParams:
    """Sizing and portfolio caps follow the risk limits, so they scale with RISK_POLICY."""
    return MomentumParams(
        # SGOV is the cash sweep's parking spot, not something to trade (D-057).
        symbols=tuple(sorted(limits.allowlist - {SWEEP_SYMBOL})),
        order_pct_equity=limits.max_order_pct_equity,
        order_notional=limits.max_order_notional,
        # Leave room for the operator and for exits at the end of the day.
        max_orders_per_day=max(1, limits.max_orders_per_day - 4),
        max_open_orders=limits.max_open_orders,
        max_positions=limits.max_open_positions,
        max_gross_pct_equity=limits.max_gross_exposure_pct_equity,
        max_buys_per_symbol_per_day=min(2, limits.max_orders_per_symbol_per_day),
        max_quote_age=limits.max_quote_age,
    )


@dataclass
class MomentumRunner(StrategyRunner):
    name: str = MOMENTUM
    params: MomentumParams | None = None

    def _intent(
        self, broker: Broker, *, now: datetime, clock: Callable[[], datetime]
    ) -> SymbolIntent | Skip:
        p = self.params or momentum_params(self.limits)
        today = now.astimezone(MARKET_TZ).date()
        session = broker.get_session(today)
        if session is None or now < session.open_at or now >= session.close_at:
            return "hold"
        account = broker.get_account()
        snapshot = broker.get_broker_snapshot()
        symbols = sorted(set(p.symbols) | {pos.symbol for pos in snapshot.positions})
        bars = {
            s: broker.get_intraday_bars(
                s, minutes=p.bar_minutes, start=now - p.bar_lookback, end=now
            )
            for s in symbols
        }
        # Quotes last, so they are as fresh as possible. One bad symbol does not
        # stop the others: it simply has no quote and is skipped this minute.
        quotes: dict[str, Quote] = {}
        for s in symbols:
            try:
                quotes[s] = broker.get_quote(s)
            except BrokerError as e:
                log.warning("strategy.quote_unavailable", symbol=s, error=type(e).__name__)
        view = MomentumView(
            now=clock(),
            session=session,
            account=account,
            snapshot=snapshot,
            quotes=quotes,
            bars=bars,
            paused=self.paused(now),
        )
        chosen = momentum.decide(view, p)
        return "hold" if chosen is None else chosen


def core_params(limits: RiskLimits) -> CoreParams:
    """Core sizing follows the risk limits; every weight must fit the per-position cap."""
    for sym, weight in CORE_WEIGHTS:
        if sym not in limits.allowlist or weight >= limits.max_position_pct_equity:
            raise ValueError(f"core weight for {sym} does not fit the risk limits")
    return CoreParams(
        weights=CORE_WEIGHTS,
        order_pct_equity=limits.max_order_pct_equity,
        order_notional=limits.max_order_notional,
        position_notional=limits.max_position_notional,
        max_orders_per_day=max(1, limits.max_orders_per_day - 4),
        max_open_orders=limits.max_open_orders,
        max_gross_pct_equity=limits.max_gross_exposure_pct_equity,
        max_quote_age=limits.max_quote_age,
    )


def sweep_params(limits: RiskLimits) -> SweepParams:
    """The sweep stays at 95% of SGOV's own position cap, clear of the hard limit."""
    pct, notional = (
        limits.cash_sweep_max_position_pct_equity,
        limits.cash_sweep_max_position_notional,
    )
    if limits.cash_sweep_symbol != SWEEP_SYMBOL or pct is None or notional is None:
        raise ValueError(f"{SWEEP_SYMBOL} is not the policy's cash sweep symbol")
    return SweepParams(
        cap_pct_equity=pct * Decimal("0.95"),
        cap_notional=notional * Decimal("0.95"),
        order_pct_equity=limits.max_order_pct_equity,
        order_notional=limits.max_order_notional,
        max_gross_pct_equity=limits.max_gross_exposure_pct_equity,
        max_orders_per_day=max(1, limits.max_orders_per_day - 4),
        max_buys_per_day=limits.max_orders_per_symbol_per_day,
        max_open_orders=limits.max_open_orders,
        max_quote_age=limits.max_quote_age,
    )


@dataclass
class CoreMomentumRunner(StrategyRunner):
    """Long-term core (D-055), intraday momentum, and the SGOV cash sweep (D-057).

    At most one proposal per call, in this order: a sweep sell (frees cash),
    the core, momentum, then a sweep buy (parks what is left). Momentum never
    buys or sells the core symbols or SGOV, so its exits leave them held.
    """

    name: str = MOMENTUM
    core: CoreParams | None = None
    params: MomentumParams | None = None
    sweep: SweepParams | None = None

    def _intent(
        self, broker: Broker, *, now: datetime, clock: Callable[[], datetime]
    ) -> SymbolIntent | Skip:
        c = self.core or core_params(self.limits)
        sw = self.sweep or (
            sweep_params(self.limits) if self.limits.cash_sweep_symbol == SWEEP_SYMBOL else None
        )
        parked = frozenset({sw.symbol}) if sw else frozenset()
        base = self.params or momentum_params(self.limits)
        p = replace(
            base,
            symbols=tuple(s for s in base.symbols if s not in c.symbols | parked),
            leave_alone=base.leave_alone | c.symbols | parked,
        )
        today = now.astimezone(MARKET_TZ).date()
        session = broker.get_session(today)
        if session is None or now < session.open_at or now >= session.close_at:
            return "hold"
        account = broker.get_account()
        snapshot = broker.get_broker_snapshot()
        traded = sorted((set(p.symbols) | {pos.symbol for pos in snapshot.positions}) - c.symbols)
        bars = {
            s: broker.get_intraday_bars(
                s, minutes=p.bar_minutes, start=now - p.bar_lookback, end=now
            )
            for s in traded
        }
        quotes: dict[str, Quote] = {}
        for s in sorted(set(traded) | c.symbols | parked):
            try:
                quotes[s] = broker.get_quote(s)
            except BrokerError as e:
                log.warning("strategy.quote_unavailable", symbol=s, error=type(e).__name__)
        at = clock()
        paused = self.paused(now)
        core_view = CoreView(
            now=at,
            session=session,
            account=account,
            snapshot=snapshot,
            quotes=quotes,
            paused=paused,
        )
        swept = None
        if sw is not None:
            swept = cash_sweep.decide(
                SweepView(
                    now=at,
                    session=session,
                    account=account,
                    snapshot=snapshot,
                    quotes=quotes,
                    core_shortfall=core_hold.shortfall(core_view, c),
                    paused=paused,
                ),
                sw,
            )
        if swept is not None and swept.intent.side is Side.SELL:
            return swept
        chosen = (
            core_hold.decide(core_view, c)
            or momentum.decide(
                MomentumView(
                    now=at,
                    session=session,
                    account=account,
                    snapshot=snapshot,
                    quotes=quotes,
                    bars=bars,
                    paused=paused,
                ),
                p,
            )
            or swept
        )
        return "hold" if chosen is None else chosen


RUNNERS: dict[str, Callable[[], StrategyRunner]] = {
    "spy_trend": SpyTrendRunner,
    "momentum": MomentumRunner,
    "core_momentum": CoreMomentumRunner,
}
