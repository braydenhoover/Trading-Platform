"""Read-only check of the Alpaca adapter against the owner's paper account (P3-6).

Run from ``backend/`` in a shell where the paper keys are exported:

    uv run python -m tradeplat.brokers.alpaca.probe

Reads keys from ``ALPACA_API_KEY_ID`` / ``ALPACA_API_SECRET_KEY``, or from Alpaca's
own names ``APCA_API_KEY_ID`` / ``APCA_API_SECRET_KEY``. It only sends GET requests:
it never places, changes or cancels an order. It never prints keys, account
numbers or ids. ``--record DIR`` also writes the raw responses, with ids redacted,
for replacing the doc-derived test fixtures.

Exit code 0 means every check passed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, TextIO
from uuid import uuid4

import httpx2
from pydantic import SecretStr

from tradeplat.brokers.alpaca.adapter import AlpacaPaperBroker
from tradeplat.brokers.alpaca.mapping import MARKET_TZ
from tradeplat.brokers.base import BrokerError
from tradeplat.risk.engine import instrument_problem
from tradeplat.risk.limits import PAPER_LIMITS

PROBE_SYMBOL = "SPY"
_REDACT = frozenset(
    {"id", "account_number", "asset_id", "client_order_id", "replaced_by", "replaces", "group_id"}
)


@dataclass(frozen=True)
class Result:
    name: str
    ok: bool | None  # None = informational / not checkable read-only
    detail: str


def _key(*names: str) -> str | None:
    for n in names:
        v = os.environ.get(n)
        if v:
            return v
    return None


def redact(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            k: ("REDACTED" if k in _REDACT and v is not None else redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def _default(o: Any) -> str:
    if isinstance(o, Decimal):
        return str(o)
    raise TypeError(type(o).__name__)


def run_checks(broker: AlpacaPaperBroker, *, record: Path | None = None) -> list[Result]:
    results: list[Result] = []
    raw: dict[str, Any] = {}

    def check(name: str, fn: Callable[[], Result]) -> None:
        try:
            results.append(fn())
        except BrokerError as e:
            results.append(Result(name, False, f"{type(e).__name__}: {e}"))

    def get(name: str, path: str, params: dict[str, str] | None = None, data: bool = False) -> Any:
        body = broker._get(broker._data if data else broker._trading, path, params)
        raw[name] = body
        return body

    now = datetime.now(UTC)
    today = now.astimezone(MARKET_TZ).date()

    def account() -> Result:
        a = broker.get_account()
        obj = get("account", "/v2/account")
        return Result(
            "account",
            True,
            f"equity {a.equity}, settled cash {a.settled_cash}, previous close equity "
            f"{a.previous_close_equity}, margin multiplier {obj.get('multiplier')}",
        )

    def positions_and_orders() -> Result:
        snap = broker.get_broker_snapshot()
        positions = get("positions", "/v2/positions")
        get("orders_open", "/v2/orders", {"status": "open", "limit": "500"})
        shorts = [p for p in positions if isinstance(p, dict) and p.get("side") == "short"]
        detail = f"{len(snap.positions)} positions, {len(snap.orders)} orders today or open"
        if shorts:
            detail += f"; {len(shorts)} SHORT positions (unexpected in a long-only account)"
        return Result("positions and orders", not shorts, detail)

    def quote() -> Result:
        q = broker.get_quote(PROBE_SYMBOL)
        get("snapshot", f"/v2/stocks/{PROBE_SYMBOL}/snapshot", {"feed": "iex"}, data=True)
        age = (now - q.as_of).total_seconds()
        return Result(
            "quote",
            True,
            f"{PROBE_SYMBOL} bid {q.bid} ask {q.ask} previous close {q.previous_close}, "
            f"{age:.0f} s old (stale outside market hours is normal)",
        )

    def asset() -> Result:
        # The risk engine's instrument rule (D-058) reads these fields; confirm them live.
        found = []
        for sym in (PROBE_SYMBOL, "AAPL"):
            a = broker.get_asset(sym)
            get(f"asset_{sym}", f"/v2/assets/{sym}")
            problem = instrument_problem(a, PAPER_LIMITS)
            if problem is not None:
                return Result("asset (exchange rule)", False, problem)
            found.append(f"{sym} {a.asset_class} on {a.exchange}")
        return Result("asset (exchange rule)", True, ", ".join(found))

    def daily_bars() -> Result:
        start, end = today - timedelta(days=45), today - timedelta(days=1)
        bars = broker.get_daily_bars(PROBE_SYMBOL, start=start, end=end)
        get(
            "bars",
            f"/v2/stocks/{PROBE_SYMBOL}/bars",
            {
                "timeframe": "1Day",
                "start": start.isoformat(),
                "end": end.isoformat(),
                "adjustment": "split",
                "feed": "iex",
            },
            data=True,
        )
        weekend = [b for b in bars if b.session_date.weekday() >= 5]
        ok = len(bars) >= 20 and not weekend
        last = bars[-1].session_date.isoformat() if bars else "-"
        detail = f"{len(bars)} {PROBE_SYMBOL} daily bars, last {last}"
        if weekend:
            detail += f"; {len(weekend)} dated on a weekend (bar time zone is wrong)"
        elif len(bars) < 20:
            detail += "; fewer than the 20 the starter strategy needs"
        return Result("daily bars (strategy input)", ok, detail)

    def intraday_bars() -> Result:
        start, end = now - timedelta(days=4), now - timedelta(minutes=20)
        bars = broker.get_intraday_bars(PROBE_SYMBOL, minutes=5, start=start, end=end)
        if not bars:
            return Result("5-minute bars (momentum input)", False, "no bars returned")
        last_day = bars[-1].stamped_at.astimezone(MARKET_TZ).date()
        first = next(b for b in bars if b.stamped_at.astimezone(MARKET_TZ).date() == last_day)
        return Result(
            "5-minute bars (momentum input)",
            None,
            f"{len(bars)} bars; first on {last_day} stamped "
            f"{first.stamped_at.astimezone(MARKET_TZ):%H:%M} ET "
            "(09:30 means bars are stamped at their start, D-053)",
        )

    def calendar() -> Result:
        session = broker.get_session(today)
        get("calendar", "/v2/calendar", {"start": today.isoformat(), "end": today.isoformat()})
        clock = get("clock", "/v2/clock")
        is_open = clock.get("is_open") if isinstance(clock, dict) else None
        consistent = not (is_open is True and session is None)
        what = (
            "market closed today"
            if session is None
            else f"session {session.open_at.astimezone(MARKET_TZ):%H:%M}-"
            f"{session.close_at.astimezone(MARKET_TZ):%H:%M} ET"
        )
        return Result(
            "calendar (YYYY-MM-DD dates, D-037)",
            consistent,
            f"{what}; clock says open={is_open}",
        )

    def unknown_order() -> Result:
        missing = broker.get_order(f"probe-{uuid4()}")
        return Result(
            "unknown client_order_id is 404 (D-037)",
            missing is None,
            "returned no order" if missing is None else "returned an order (unexpected)",
        )

    check("account", account)
    check("positions and orders", positions_and_orders)
    check("quote", quote)
    check("asset (exchange rule)", asset)
    check("daily bars (strategy input)", daily_bars)
    check("5-minute bars (momentum input)", intraday_bars)
    check("calendar (YYYY-MM-DD dates, D-037)", calendar)
    check("unknown client_order_id is 404 (D-037)", unknown_order)
    results.append(
        Result(
            "not checked (needs an order)",
            None,
            "duplicate client_order_id status, null submitted_at; covered in the Phase 5 run",
        )
    )

    if record is not None:
        record.mkdir(parents=True, exist_ok=True)
        for name, body in raw.items():
            path = record / f"{name}.json"
            path.write_text(json.dumps(redact(body), indent=2, default=_default) + "\n")
    return results


def report(results: list[Result], out: TextIO) -> bool:
    for r in results:
        mark = "INFO" if r.ok is None else ("PASS" if r.ok else "FAIL")
        print(f"[{mark}] {r.name}: {r.detail}", file=out)
    ok = all(r.ok is not False for r in results)
    print("All checks passed." if ok else "Some checks FAILED.", file=out)
    return ok


def main(
    argv: list[str] | None = None,
    *,
    out: TextIO = sys.stdout,
    transport: httpx2.BaseTransport | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--record", type=Path, help="write redacted raw responses here")
    args = parser.parse_args(argv)

    key_id = _key("ALPACA_API_KEY_ID", "APCA_API_KEY_ID")
    secret = _key("ALPACA_API_SECRET_KEY", "APCA_API_SECRET_KEY")
    if not key_id or not secret:
        print(
            "Paper keys not found. Export APCA_API_KEY_ID and APCA_API_SECRET_KEY "
            "(or the ALPACA_ names) in this shell first.",
            file=out,
        )
        return 2
    broker = AlpacaPaperBroker(
        key_id=SecretStr(key_id), secret_key=SecretStr(secret), transport=transport
    )
    try:
        ok = report(run_checks(broker, record=args.record), out)
    finally:
        broker.close()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
