"""Phase 3: the fake broker honours the Broker contract, and the order path works end to end."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from tradeplat.brokers import Broker, BrokerUnavailable, OrderNotCancelable, OrderRejected
from tradeplat.brokers.fake import FakeBroker
from tradeplat.domain import MarketSession, OrderProposal, OrderRequest, OrderStatus, Quote, Side
from tradeplat.risk import RiskInputs, RiskState, assess

D = Decimal
NOW = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)  # 10:00 ET


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def broker(clock: Clock) -> FakeBroker:
    b = FakeBroker(clock=clock, cash=D("100000"))
    b.quotes["AAPL"] = Quote(
        symbol="AAPL", bid=D("187.20"), ask=D("187.30"), previous_close=D("186"), as_of=NOW
    )
    b.sessions[date(2026, 12, 9)] = MarketSession(
        session_date=date(2026, 12, 9),
        open_at=datetime(2026, 12, 9, 14, 30, tzinfo=UTC),
        close_at=datetime(2026, 12, 9, 21, 0, tzinfo=UTC),
        fetched_at=NOW,
    )
    return b


def req(n: int, side: Side = Side.BUY, qty: str = "10") -> OrderRequest:
    pid = UUID(int=n)
    return OrderRequest(
        client_order_id=str(pid),
        proposal_id=pid,
        symbol="AAPL",
        side=side,
        quantity=D(qty),
        limit_price=D("187.25"),
    )


def test_fake_satisfies_the_protocol(broker: FakeBroker) -> None:
    b: Broker = broker
    assert b.actor == "broker:fake"


def test_submit_fill_and_snapshot(broker: FakeBroker) -> None:
    u = broker.submit_order(req(1))
    assert u.status is OrderStatus.ACCEPTED
    broker.fill(u.client_order_id, D("4"), D("187.20"))
    broker.fill(u.client_order_id, D("6"), D("187.25"))
    got = broker.get_order(u.client_order_id)
    assert got is not None
    assert got.status is OrderStatus.FILLED
    assert got.average_fill_price == D("187.23")
    snap = broker.get_broker_snapshot()
    assert snap.positions[0].quantity == D("10")
    assert snap.orders[0].is_open is False
    acct = broker.get_account()
    assert acct.settled_cash == D("100000") - D("1872.30")
    assert acct.long_market_value == D("10") * D("187.25")


def test_duplicate_client_order_id_cannot_create_a_second_order(broker: FakeBroker) -> None:
    broker.submit_order(req(1))
    with pytest.raises(OrderRejected):
        broker.submit_order(req(1))
    assert len(broker.get_broker_snapshot().orders) == 1


def test_lost_response_still_leaves_one_findable_order(broker: FakeBroker) -> None:
    broker.lose_next_submit_response = BrokerUnavailable("timeout")
    with pytest.raises(BrokerUnavailable):
        broker.submit_order(req(1))
    found = broker.get_order(str(UUID(int=1)))
    assert found is not None
    assert found.status is OrderStatus.ACCEPTED


def test_cannot_sell_more_than_held(broker: FakeBroker) -> None:
    with pytest.raises(OrderRejected):
        broker.submit_order(req(1, Side.SELL, "1"))


def test_cancel_and_cancel_all(broker: FakeBroker) -> None:
    broker.submit_order(req(1))
    broker.submit_order(req(2))
    broker.cancel_order(str(UUID(int=1)))
    with pytest.raises(OrderNotCancelable):
        broker.cancel_order(str(UUID(int=1)))
    broker.cancel_all_orders()
    assert all(not o.is_open for o in broker.get_broker_snapshot().orders)


def test_yesterdays_closed_orders_drop_out_but_open_ones_stay(
    broker: FakeBroker, clock: Clock
) -> None:
    broker.submit_order(req(1))
    broker.submit_order(req(2))
    broker.cancel_order(str(UUID(int=1)))
    clock.now = NOW + timedelta(days=1)
    ids = {o.client_order_id for o in broker.get_broker_snapshot().orders}
    assert ids == {str(UUID(int=2))}


def test_injected_failure(broker: FakeBroker) -> None:
    broker.fail_next["get_account"] = BrokerUnavailable("down")
    with pytest.raises(BrokerUnavailable):
        broker.get_account()
    broker.get_account()  # only the next call fails


def test_proposal_to_fill_through_the_risk_engine(broker: FakeBroker) -> None:
    """Broker reads feed the risk engine; only an approved decision reaches submit."""
    proposal = OrderProposal(
        proposal_id=UUID(int=7),
        proposed_by="operator",
        created_at=NOW,
        symbol="AAPL",
        side=Side.BUY,
        quantity=D("10"),
        limit_price=D("187.25"),
    )
    acct = broker.get_account()
    inputs = RiskInputs(
        account=acct,
        broker=broker.get_broker_snapshot(),
        quote=broker.get_quote("AAPL"),
        asset=broker.get_asset("AAPL"),
        session=broker.get_session(date(2026, 12, 9)),
        state=RiskState(
            kill_switch_set=False,
            last_reconciliation_passed_at=NOW,
            start_of_day_equity=acct.equity,
            start_of_week_equity=acct.equity,
            peak_end_of_day_equity=acct.equity,
            consecutive_losing_round_trips=0,
            consecutive_submit_failures=0,
        ),
    )
    assessment = assess(proposal, inputs, now=NOW)
    assert assessment.decision.approved, assessment.decision.checks
    request = OrderRequest.from_approved(proposal, assessment.decision)
    update = broker.submit_order(request)
    broker.fill(update.client_order_id, D("10"), D("187.25"))
    assert broker.get_broker_snapshot().positions[0].quantity == D("10")

    # The same proposal again is now a duplicate and is rejected by the engine.
    again = assess(
        proposal,
        inputs.model_copy(update={"broker": broker.get_broker_snapshot()}),
        now=NOW + timedelta(seconds=5),
    )
    assert not again.decision.approved


def test_unknown_asset_reads_as_a_nasdaq_common_stock_and_overrides_win() -> None:
    broker = FakeBroker(clock=lambda: NOW, cash=D("100000"))
    a = broker.get_asset("AAPL")
    assert (a.symbol, a.exchange, a.asset_class, a.status, a.tradable, a.as_of) == (
        "AAPL",
        "NASDAQ",
        "us_equity",
        "active",
        True,
        NOW,
    )
    broker.assets["AAPL"] = a.model_copy(update={"exchange": "OTC"})
    assert broker.get_asset("AAPL").exchange == "OTC"
