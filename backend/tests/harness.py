"""Shared Phase 4 test harness: a fake broker, an in-memory ledger and a clock,
set up so that a baseline AAPL buy passes every risk check."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from tradeplat.brokers.fake import FakeBroker
from tradeplat.domain import AuditEvent, AuditEventType, MarketSession, OrderProposal, Quote, Side
from tradeplat.execution.kill_switch import clear_kill_switch, set_kill_switch
from tradeplat.execution.ledger import Ledger
from tradeplat.execution.reconcile import ReconciliationState
from tradeplat.execution.records import EquityMark

D = Decimal
NOW = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)  # Wednesday 10:00 ET
TODAY = date(2026, 12, 9)


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw: float) -> None:
        self.now += timedelta(**kw)


def make_broker(clock: Clock, cash: str = "100000") -> FakeBroker:
    b = FakeBroker(clock=clock, cash=D(cash))
    set_quote(b, "AAPL", "187.20", "187.30", clock.now)
    set_quote(b, "MSFT", "400.00", "400.10", clock.now)
    b.sessions[TODAY] = MarketSession(
        session_date=TODAY,
        open_at=datetime(2026, 12, 9, 14, 30, tzinfo=UTC),
        close_at=datetime(2026, 12, 9, 21, 0, tzinfo=UTC),
        fetched_at=clock.now,
    )
    return b


def set_quote(b: FakeBroker, symbol: str, bid: str, ask: str, at: datetime) -> None:
    mid = (D(bid) + D(ask)) / 2
    b.quotes[symbol] = Quote(symbol=symbol, bid=D(bid), ask=D(ask), previous_close=mid, as_of=at)


def tick(clock: Clock, broker: FakeBroker, seconds: float) -> None:
    """Advance time and keep quotes fresh."""
    clock.advance(seconds=seconds)
    for s, q in list(broker.quotes.items()):
        broker.quotes[s] = q.model_copy(update={"as_of": clock.now})


def mark_equity(ledger: Ledger, day: date, equity: str, at: datetime) -> None:
    ledger.append(
        AuditEvent.of(
            event_type=AuditEventType.EQUITY_MARKED,
            actor="reconciler",
            correlation_id=ledger.streams.equity,
            occurred_at=at,
            subject=EquityMark(session_date=day, previous_close_equity=D(equity)),
        )
    )


def pass_reconciliation(ledger: Ledger, at: datetime) -> None:
    """A passing reconciliation that saw an empty account."""
    ledger.append(
        AuditEvent.of(
            event_type=AuditEventType.RECONCILIATION_PASSED,
            actor="reconciler",
            correlation_id=ledger.streams.reconciliation,
            occurred_at=at,
            subject=ReconciliationState(positions={}, orders={}, baseline=True, broker_as_of=at),
        )
    )


def arm(ledger: Ledger, clock: Clock, *, equity: str = "100000") -> None:
    """Startup set, a passing reconciliation, today's equity mark, operator clear."""
    set_kill_switch(ledger, None, actor="operator", reason="startup", now=clock.now)
    mark_equity(ledger, TODAY, equity, clock.now)
    pass_reconciliation(ledger, clock.now)
    clear_kill_switch(ledger, actor="operator", reason="armed", now=clock.now)


def proposal(
    clock: Clock,
    *,
    side: Side = Side.BUY,
    symbol: str = "AAPL",
    qty: str = "10",
    price: str = "187.25",
    pid: UUID | None = None,
) -> OrderProposal:
    return OrderProposal(
        proposal_id=pid or uuid4(),
        proposed_by="operator",
        created_at=clock.now,
        symbol=symbol,
        side=side,
        quantity=D(qty),
        limit_price=D(price),
    )
