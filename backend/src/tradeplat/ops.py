"""Operator command line and the reconciliation worker (paper only).

    python -m tradeplat.ops kill-switch status
    python -m tradeplat.ops kill-switch set --reason "..."
    python -m tradeplat.ops kill-switch clear --reason "..."
    python -m tradeplat.ops reconcile [--rebaseline]
    python -m tradeplat.ops propose --symbol AAPL --side buy --qty 10 --limit 187.25
    python -m tradeplat.ops run [--interval 60]

Everything an operator does here is audited with actor ``operator``. There is
deliberately no HTTP endpoint for any of it: the API has no authentication in
M1, and only someone with shell access to the host may arm or disarm trading.
Credentials come from the environment only (see .env.example).
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import TextIO
from uuid import uuid4

from tradeplat.brokers.base import Broker
from tradeplat.domain.orders import OrderProposal
from tradeplat.domain.types import Side
from tradeplat.execution.kill_switch import (
    OPERATOR,
    KillSwitchError,
    clear_kill_switch,
    read_status,
    set_kill_switch,
)
from tradeplat.execution.ledger import Ledger
from tradeplat.execution.pipeline import handle_proposal
from tradeplat.execution.reconcile import reconcile
from tradeplat.logging import get_logger

log = get_logger(__name__)

WORKER = "worker"
DEFAULT_INTERVAL_SECONDS = 60  # well inside the 5-minute reconciliation freshness limit


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Context:
    ledger: Ledger
    broker: Broker
    clock: Callable[[], datetime] = utc_now
    out: TextIO = sys.stdout
    sleep: Callable[[float], None] = time.sleep


def _decimal(value: str) -> Decimal:
    try:
        d = Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from None
    if not d.is_finite():
        raise argparse.ArgumentTypeError(f"not a finite number: {value!r}")
    return d


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tradeplat.ops", description=(__doc__ or "").split("\n")[0]
    )
    sub = parser.add_subparsers(dest="command", required=True)

    ks = sub.add_parser("kill-switch", help="show, set or clear the kill switch")
    ks_sub = ks.add_subparsers(dest="action", required=True)
    ks_sub.add_parser("status")
    for action in ("set", "clear"):
        p = ks_sub.add_parser(action)
        p.add_argument("--reason", required=True)

    rec = sub.add_parser("reconcile", help="reconcile once with the broker")
    rec.add_argument(
        "--rebaseline",
        action="store_true",
        help="accept the broker's current state as the baseline (after investigating)",
    )

    prop = sub.add_parser("propose", help="send one limit-order proposal through the risk engine")
    prop.add_argument("--symbol", required=True)
    prop.add_argument("--side", required=True, choices=[s.value for s in Side])
    prop.add_argument("--qty", required=True, type=_decimal)
    prop.add_argument("--limit", required=True, type=_decimal)
    prop.add_argument("--rationale")

    run = sub.add_parser("run", help="worker: set the kill switch, then reconcile periodically")
    run.add_argument("--interval", type=int, default=DEFAULT_INTERVAL_SECONDS)
    run.add_argument("--iterations", type=int, default=None, help=argparse.SUPPRESS)
    return parser


def _print_status(ctx: Context) -> None:
    s = read_status(ctx.ledger)
    state = "SET" if s.is_set else "clear"
    when = s.changed_at.isoformat() if s.changed_at else "-"
    print(f"kill switch: {state} (by {s.actor or '-'} at {when}): {s.reason}", file=ctx.out)


def run_worker(ctx: Context, *, interval: int, iterations: int | None = None) -> None:
    """Startup sets the kill switch (RISK_POLICY: default at startup is set)."""
    set_kill_switch(ctx.ledger, ctx.broker, actor=WORKER, reason="startup", now=ctx.clock())
    n = 0
    while iterations is None or n < iterations:
        n += 1
        try:
            result = reconcile(ctx.ledger, ctx.broker, clock=ctx.clock)
            log.info("worker.reconciled", status=result.status, issues=result.issues)
        except Exception:
            # Never die silently: log, and the next run tries again. Stale
            # reconciliation makes the risk engine reject in the meantime.
            log.exception("worker.reconcile_crashed")
        if iterations is None or n < iterations:
            ctx.sleep(interval)


def main(argv: Sequence[str] | None, ctx_factory: Callable[[], Context]) -> int:
    args = build_parser().parse_args(argv)
    ctx = ctx_factory()
    try:
        if args.command == "kill-switch":
            if args.action == "set":
                set_kill_switch(
                    ctx.ledger, ctx.broker, actor=OPERATOR, reason=args.reason, now=ctx.clock()
                )
            elif args.action == "clear":
                clear_kill_switch(ctx.ledger, actor=OPERATOR, reason=args.reason, now=ctx.clock())
            _print_status(ctx)
        elif args.command == "reconcile":
            result = reconcile(
                ctx.ledger,
                ctx.broker,
                clock=ctx.clock,
                rebaseline_by=OPERATOR if args.rebaseline else None,
            )
            print(f"reconciliation: {result.status}", file=ctx.out)
            for issue in result.issues:
                print(f"  - {issue}", file=ctx.out)
            return 0 if result.status == "passed" else 1
        elif args.command == "propose":
            proposal = OrderProposal(
                proposal_id=uuid4(),
                proposed_by=OPERATOR,
                created_at=ctx.clock(),
                symbol=args.symbol,
                side=Side(args.side),
                quantity=args.qty,
                limit_price=args.limit,
                rationale=args.rationale,
            )
            res = handle_proposal(ctx.ledger, ctx.broker, proposal, clock=ctx.clock)
            print(f"proposal {proposal.proposal_id}: {res.outcome}", file=ctx.out)
            for c in res.decision.checks:
                if not c.passed:
                    print(f"  - {c.name}: {c.detail}", file=ctx.out)
            return 0 if res.outcome == "submitted" else 1
        elif args.command == "run":
            run_worker(ctx, interval=args.interval, iterations=args.iterations)
    except KillSwitchError as e:
        print(f"refused: {e}", file=ctx.out)
        return 2
    return 0


def _production_context() -> Context:  # pragma: no cover - needs real credentials
    from tradeplat.brokers.alpaca.adapter import AlpacaPaperBroker
    from tradeplat.config import get_settings
    from tradeplat.db import get_engine
    from tradeplat.execution.ledger import PostgresLedger
    from tradeplat.logging import configure_logging, register_secrets

    settings = get_settings()  # TRADING_MODE must be "paper"
    configure_logging(settings.LOG_LEVEL)
    register_secrets(settings.secret_values())
    if settings.ALPACA_API_KEY_ID is None or settings.ALPACA_API_SECRET_KEY is None:
        raise SystemExit("ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY must be set (paper keys)")
    broker = AlpacaPaperBroker(
        key_id=settings.ALPACA_API_KEY_ID, secret_key=settings.ALPACA_API_SECRET_KEY
    )
    return Context(ledger=PostgresLedger(get_engine()), broker=broker)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(None, _production_context))
