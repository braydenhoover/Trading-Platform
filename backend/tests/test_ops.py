"""Phase 4: operator CLI and worker."""

from __future__ import annotations

import io
from decimal import Decimal

import pytest

from tests.harness import TODAY, Clock, arm, make_broker, mark_equity
from tradeplat.brokers.fake import FakeBroker
from tradeplat.domain import AuditEventType
from tradeplat.execution.kill_switch import read_status
from tradeplat.execution.ledger import InMemoryLedger
from tradeplat.ops import Context, main, run_worker


@pytest.fixture
def ctx() -> Context:
    clock = Clock()
    return Context(
        ledger=InMemoryLedger(),
        broker=make_broker(clock),
        clock=clock,
        out=io.StringIO(),
        sleep=lambda _s: None,
    )


def _run(ctx: Context, *argv: str) -> tuple[int, str]:
    assert isinstance(ctx.out, io.StringIO)
    ctx.out.seek(0)
    ctx.out.truncate()
    code = main(list(argv), lambda: ctx)
    return code, ctx.out.getvalue()


def test_status_defaults_to_set(ctx: Context) -> None:
    code, out = _run(ctx, "kill-switch", "status")
    assert code == 0
    assert "SET" in out


def test_operator_arms_after_reconciling(ctx: Context) -> None:
    code, out = _run(ctx, "kill-switch", "clear", "--reason", "go")
    assert code == 2
    assert "refused" in out
    assert _run(ctx, "reconcile")[0] == 0
    code, out = _run(ctx, "kill-switch", "clear", "--reason", "go")
    assert code == 0
    assert "clear" in out
    assert not read_status(ctx.ledger).is_set
    assert read_status(ctx.ledger).actor == "operator"


def test_operator_sets(ctx: Context) -> None:
    arm(ctx.ledger, ctx.clock)  # type: ignore[arg-type]
    code, _ = _run(ctx, "kill-switch", "set", "--reason", "lunch")
    assert code == 0
    status = read_status(ctx.ledger)
    assert status.is_set
    assert (status.actor, status.reason) == ("operator", "lunch")


def test_propose_goes_through_the_risk_engine(ctx: Context) -> None:
    code, out = _run(
        ctx, "propose", "--symbol", "AAPL", "--side", "buy", "--qty", "10", "--limit", "187.25"
    )
    assert code == 1  # kill switch is set by default
    assert "kill_switch_clear" in out
    arm(ctx.ledger, ctx.clock)  # type: ignore[arg-type]
    code, out = _run(
        ctx, "propose", "--symbol", "AAPL", "--side", "buy", "--qty", "10", "--limit", "187.25"
    )
    assert code == 0, out
    assert "submitted" in out


@pytest.mark.parametrize("qty", ["abc", "NaN", "Infinity"])
def test_propose_rejects_bad_numbers(ctx: Context, qty: str) -> None:
    with pytest.raises(SystemExit):
        _run(ctx, "propose", "--symbol", "AAPL", "--side", "buy", "--qty", qty, "--limit", "1")


def test_rebaseline_is_audited_as_operator(ctx: Context) -> None:
    assert isinstance(ctx.broker, FakeBroker)
    _run(ctx, "reconcile")
    ctx.broker.positions["MSFT"] = (Decimal("1"), Decimal("400"))
    code, out = _run(ctx, "reconcile")
    assert code == 1
    assert "mismatch" in out
    code, _ = _run(ctx, "reconcile", "--rebaseline")
    assert code == 0
    assert isinstance(ctx.ledger, InMemoryLedger)
    assert ctx.ledger.of_type(AuditEventType.RECONCILIATION_PASSED)[-1].actor == "operator"


def test_worker_sets_the_switch_at_startup_and_reconciles(ctx: Context) -> None:
    arm(ctx.ledger, ctx.clock)  # type: ignore[arg-type]
    mark_equity(ctx.ledger, TODAY, "100000", ctx.clock())
    run_worker(ctx, interval=60, iterations=3)
    status = read_status(ctx.ledger)
    assert status.is_set
    assert (status.actor, status.reason) == ("worker", "startup")
    assert isinstance(ctx.ledger, InMemoryLedger)
    assert len(ctx.ledger.of_type(AuditEventType.RECONCILIATION_PASSED)) == 1 + 3


def test_worker_survives_a_crashing_run(ctx: Context) -> None:
    assert isinstance(ctx.broker, FakeBroker)
    calls = {"n": 0}
    original = ctx.broker.get_broker_snapshot

    def boom():  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("bug")
        return original()

    ctx.broker.get_broker_snapshot = boom  # type: ignore[method-assign]
    run_worker(ctx, interval=60, iterations=2)
    assert isinstance(ctx.ledger, InMemoryLedger)
    assert len(ctx.ledger.of_type(AuditEventType.RECONCILIATION_PASSED)) == 1
