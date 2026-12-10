"""The risk engine: judges one proposal against RISK_POLICY. Pure and fail-closed.

- Pure: no I/O and no clock reads. The caller passes ``now`` and every input.
- Fail closed: a missing input, a stale input, an input stamped in the future, or
  an unexpected error inside a check is a failed check, so the order is rejected.
- Every check runs, even after one fails, so the audit trail shows the full picture.
- The engine never sets the kill switch itself. It reports the reasons the kill
  switch must be set (loss limits, losing streak, submit failures) and the
  execution layer (Phase 4) acts on them and audits the change.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from tradeplat.domain.market import AccountSnapshot, Asset, BrokerSnapshot, MarketSession, Quote
from tradeplat.domain.orders import CheckResult, OrderProposal, RiskDecision
from tradeplat.domain.types import DomainModel, Side
from tradeplat.risk.inputs import RiskInputs, RiskState
from tradeplat.risk.limits import PAPER_LIMITS, RiskLimits

MARKET_TZ = ZoneInfo("America/New_York")


class RiskAssessment(DomainModel):
    decision: RiskDecision
    # Non-empty means the kill switch must be set, whatever the decision.
    kill_switch_reasons: tuple[str, ...]


class _MissingInputError(Exception):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


class _Fail(Exception):
    """Raised by a check to fail with a detail message."""


def _need[T](value: T | None, name: str) -> T:
    if value is None:
        raise _MissingInputError(name)
    return value


@dataclass(frozen=True, slots=True)
class _Ctx:
    p: OrderProposal
    inputs: RiskInputs
    now: datetime
    limits: RiskLimits

    @property
    def account(self) -> AccountSnapshot:
        return _need(self.inputs.account, "account snapshot")

    @property
    def broker(self) -> BrokerSnapshot:
        return _need(self.inputs.broker, "positions snapshot")

    @property
    def quote(self) -> Quote:
        quote = _need(self.inputs.quote, "quote")
        if quote.symbol != self.p.symbol:
            raise _Fail(f"quote is for {quote.symbol}, not {self.p.symbol}")
        return quote

    @property
    def asset(self) -> Asset:
        asset = _need(self.inputs.asset, "asset metadata")
        if asset.symbol != self.p.symbol:
            raise _Fail(f"asset metadata is for {asset.symbol}, not {self.p.symbol}")
        return asset

    @property
    def session(self) -> MarketSession:
        return _need(self.inputs.session, "market calendar")

    @property
    def state(self) -> RiskState:
        return _need(self.inputs.state, "risk state")

    @property
    def is_buy(self) -> bool:
        return self.p.side is Side.BUY

    @property
    def notional(self) -> Decimal:
        return self.p.quantity * self.p.limit_price

    @property
    def equity(self) -> Decimal:
        equity = self.account.equity
        if equity <= 0:
            raise _Fail(f"equity {equity} is not positive")
        return equity

    @property
    def reference(self) -> Decimal:
        return self.quote.midpoint

    def market_now(self) -> datetime:
        return self.now.astimezone(MARKET_TZ)

    def open_buy_notional(self, symbol: str | None = None) -> Decimal:
        return sum(
            (
                o.remaining_quantity * o.limit_price
                for o in self.broker.orders
                if o.is_open and o.side is Side.BUY and (symbol is None or o.symbol == symbol)
            ),
            Decimal(0),
        )


# ---------- freshness ----------


def _fresh(ctx: _Ctx, as_of: datetime, max_age: timedelta) -> str:
    age = ctx.now - as_of
    if age < -ctx.limits.max_clock_skew:
        raise _Fail(f"stamped {-age} in the future")
    if age > max_age:
        raise _Fail(f"{age} old, limit {max_age}")
    return f"{max(age, timedelta(0))} old"


def _account_fresh(ctx: _Ctx) -> str:
    return _fresh(ctx, ctx.account.as_of, ctx.limits.max_account_age)


def _positions_fresh(ctx: _Ctx) -> str:
    return _fresh(ctx, ctx.broker.as_of, ctx.limits.max_positions_age)


def _quote_fresh(ctx: _Ctx) -> str:
    return _fresh(ctx, ctx.quote.as_of, ctx.limits.max_quote_age)


def _asset_fresh(ctx: _Ctx) -> str:
    return _fresh(ctx, ctx.asset.as_of, ctx.limits.max_asset_age)


def _reconciliation_fresh(ctx: _Ctx) -> str:
    at = _need(ctx.state.last_reconciliation_passed_at, "last passing reconciliation")
    return _fresh(ctx, at, ctx.limits.max_reconciliation_age)


def _calendar_current(ctx: _Ctx) -> str:
    session = ctx.session
    today = ctx.market_now().date()
    if session.session_date != today:
        raise _Fail(f"calendar is for {session.session_date}, today is {today}")
    if session.fetched_at.astimezone(MARKET_TZ).date() != today:
        raise _Fail("calendar was not fetched today")
    if session.fetched_at - ctx.now > ctx.limits.max_clock_skew:
        raise _Fail("calendar fetch time is in the future")
    return f"session {today}"


# ---------- kill switch and loss limits ----------


def _kill_switch_clear(ctx: _Ctx) -> str:
    if ctx.state.kill_switch_set:
        raise _Fail("kill switch is set")
    return "clear"


def _loss(ctx: _Ctx, baseline: Decimal | None, name: str, pct: Decimal) -> str:
    base = _need(baseline, name)
    floor = base * (1 - pct)
    equity = ctx.account.equity
    if equity <= floor:
        raise _Fail(f"equity {equity} at or below {floor} ({pct:%} below {name})")
    return f"equity {equity} above {floor}"


def _daily_loss(ctx: _Ctx) -> str:
    return _loss(
        ctx, ctx.state.start_of_day_equity, "start-of-day equity", ctx.limits.daily_loss_pct
    )


def _weekly_loss(ctx: _Ctx) -> str:
    return _loss(
        ctx, ctx.state.start_of_week_equity, "start-of-week equity", ctx.limits.weekly_loss_pct
    )


def _drawdown(ctx: _Ctx) -> str:
    return _loss(
        ctx, ctx.state.peak_end_of_day_equity, "peak end-of-day equity", ctx.limits.max_drawdown_pct
    )


def _losing_streak(ctx: _Ctx) -> str:
    n, cap = ctx.state.consecutive_losing_round_trips, ctx.limits.max_consecutive_losing_round_trips
    if n >= cap:
        raise _Fail(f"{n} consecutive losing round trips, limit {cap}")
    return f"{n} of {cap}"


def _submit_failures(ctx: _Ctx) -> str:
    n, cap = ctx.state.consecutive_submit_failures, ctx.limits.max_consecutive_submit_failures
    if n >= cap:
        raise _Fail(f"{n} consecutive submit failures, limit {cap}")
    return f"{n} of {cap}"


# ---------- instrument and order shape ----------


def instrument_problem(asset: Asset, limits: RiskLimits) -> str | None:
    """Why ``asset`` is outside the instrument universe (D-058), or None if it is inside.

    Inside means: an active, tradable US equity listed on a major exchange whose
    name matches no excluded pattern (leveraged/inverse funds, warrants and so on).
    """
    if asset.asset_class != "us_equity":
        return f"{asset.symbol} is class {asset.asset_class!r}, not us_equity"
    if asset.status != "active" or not asset.tradable:
        return f"{asset.symbol} is not active and tradable"
    if asset.exchange not in limits.allowed_exchanges:
        return f"{asset.symbol} is listed on {asset.exchange!r}, not a major exchange"
    for pattern in limits.excluded_name_patterns:
        if re.search(pattern, asset.name, flags=re.IGNORECASE):
            return f"{asset.symbol} name {asset.name!r} matches excluded pattern {pattern!r}"
    return None


def _symbol_allowed(ctx: _Ctx) -> str:
    problem = instrument_problem(ctx.asset, ctx.limits)
    if problem is not None:
        raise _Fail(problem)
    return f"{ctx.asset.symbol} on {ctx.asset.exchange}"


def _limit_day_only(ctx: _Ctx) -> str:
    if (ctx.p.order_type, ctx.p.time_in_force) != ("limit", "day"):
        raise _Fail(f"{ctx.p.order_type}/{ctx.p.time_in_force}")
    return "limit/day"


def _whole_shares(ctx: _Ctx) -> str:
    q = ctx.p.quantity
    if q != q.to_integral_value():
        raise _Fail(f"{q} is not a whole number of shares")
    return str(q)


def _max_shares(ctx: _Ctx) -> str:
    q, cap = ctx.p.quantity, ctx.limits.max_shares_per_order
    if q > cap:
        raise _Fail(f"{q} shares, limit {cap}")
    return f"{q} of {cap}"


def _min_price(ctx: _Ctx) -> str:
    ref, floor = ctx.reference, ctx.limits.min_reference_price
    if ref < floor:
        raise _Fail(f"reference {ref} below {floor}")
    return f"reference {ref}"


def _price_collar(ctx: _Ctx) -> str:
    ref, pct, limit = ctx.reference, ctx.limits.price_collar_pct, ctx.p.limit_price
    if ctx.is_buy:
        cap = ref * (1 + pct)
        if limit > cap:
            raise _Fail(f"buy limit {limit} above {cap} (reference {ref} + {pct:%})")
        return f"buy limit {limit} <= {cap}"
    floor = ref * (1 - pct)
    if limit < floor:
        raise _Fail(f"sell limit {limit} below {floor} (reference {ref} - {pct:%})")
    return f"sell limit {limit} >= {floor}"


def _previous_close_band(ctx: _Ctx) -> str:
    prev, pct, limit = (
        ctx.quote.previous_close,
        ctx.limits.previous_close_band_pct,
        ctx.p.limit_price,
    )
    lo, hi = prev * (1 - pct), prev * (1 + pct)
    if not lo <= limit <= hi:
        raise _Fail(f"limit {limit} outside [{lo}, {hi}] (previous close {prev} ± {pct:%})")
    return f"limit {limit} within [{lo}, {hi}]"


def _trading_window(ctx: _Ctx) -> str:
    session, lim = ctx.session, ctx.limits
    local = ctx.market_now()
    day = local.date()
    start = max(
        session.open_at + lim.session_open_buffer,
        datetime.combine(day, lim.earliest_entry_et, MARKET_TZ),
    )
    end = min(
        session.close_at - lim.session_close_buffer,
        datetime.combine(day, lim.latest_entry_et, MARKET_TZ),
    )
    window = f"{start.astimezone(MARKET_TZ):%H:%M}-{end.astimezone(MARKET_TZ):%H:%M} ET"
    if not start <= ctx.now <= end:
        raise _Fail(f"{local:%H:%M:%S} ET is outside {window}")
    return window


# ---------- sizing and exposure ----------


def _max_order_notional(ctx: _Ctx) -> str:
    if not ctx.is_buy:
        # Sells only reduce a held position (long_only); exempt per D-034.
        return "sells exempt"
    cap = min(ctx.equity * ctx.limits.max_order_pct_equity, ctx.limits.max_order_notional)
    if ctx.notional > cap:
        raise _Fail(f"notional {ctx.notional} above {cap}")
    return f"notional {ctx.notional} <= {cap}"


def _long_only(ctx: _Ctx) -> str:
    if ctx.is_buy:
        return "buy"
    held = max(ctx.broker.position_quantity(ctx.p.symbol), Decimal(0))
    pending = sum(
        (
            o.remaining_quantity
            for o in ctx.broker.orders
            if o.is_open and o.side is Side.SELL and o.symbol == ctx.p.symbol
        ),
        Decimal(0),
    )
    available = held - pending
    if ctx.p.quantity > available:
        raise _Fail(f"sell {ctx.p.quantity} exceeds {available} available ({held} held)")
    return f"sell {ctx.p.quantity} of {available} available"


def _max_position(ctx: _Ctx) -> str:
    if not ctx.is_buy:
        return "not applicable to sells"
    lim = ctx.limits
    cap = min(ctx.equity * lim.max_position_pct_equity, lim.max_position_notional)
    held = max(ctx.broker.position_quantity(ctx.p.symbol), Decimal(0)) * ctx.reference
    total = held + ctx.open_buy_notional(ctx.p.symbol) + ctx.notional
    if total > cap:
        raise _Fail(f"position would be {total}, limit {cap}")
    return f"position {total} <= {cap}"


def _max_gross_exposure(ctx: _Ctx) -> str:
    if not ctx.is_buy:
        return "not applicable to sells"
    cap = ctx.equity * ctx.limits.max_gross_exposure_pct_equity
    total = ctx.account.long_market_value + ctx.open_buy_notional() + ctx.notional
    if total > cap:
        raise _Fail(f"gross exposure would be {total}, limit {cap}")
    return f"gross {total} <= {cap}"


def _max_open_positions(ctx: _Ctx) -> str:
    if not ctx.is_buy:
        return "not applicable to sells"
    broker, cap = ctx.broker, ctx.limits.max_open_positions
    names = {p.symbol for p in broker.positions if p.quantity != 0} | {
        o.symbol for o in broker.orders if o.is_open and o.side is Side.BUY
    }
    if ctx.p.symbol not in names and len(names) >= cap:
        raise _Fail(f"{len(names)} positions held or pending, limit {cap}")
    return f"{len(names | {ctx.p.symbol})} of {cap}"


def _settled_cash(ctx: _Ctx) -> str:
    if not ctx.is_buy:
        return "not applicable to sells"
    cash = ctx.account.settled_cash
    need = ctx.open_buy_notional() + ctx.notional
    if need > cash:
        raise _Fail(f"needs {need} with open buys, settled cash {cash}")
    return f"{need} <= settled cash {cash}"


# ---------- order flow ----------


def _orders_today(ctx: _Ctx, symbol: str | None = None) -> int:
    today = ctx.market_now().date()
    return sum(
        1
        for o in ctx.broker.orders
        if o.submitted_at.astimezone(MARKET_TZ).date() == today
        and (symbol is None or o.symbol == symbol)
    )


def _max_orders_per_day(ctx: _Ctx) -> str:
    n, cap = _orders_today(ctx) + 1, ctx.limits.max_orders_per_day
    if n > cap:
        raise _Fail(f"would be order {n} today, limit {cap}")
    return f"order {n} of {cap}"


def _max_orders_per_symbol(ctx: _Ctx) -> str:
    if not ctx.is_buy:
        # Sells only reduce a held position (long_only); exempt per D-034.
        return "sells exempt"
    n, cap = _orders_today(ctx, ctx.p.symbol) + 1, ctx.limits.max_orders_per_symbol_per_day
    if n > cap:
        raise _Fail(f"would be {ctx.p.symbol} order {n} today, limit {cap}")
    return f"order {n} of {cap}"


def _max_open_orders(ctx: _Ctx) -> str:
    n = sum(1 for o in ctx.broker.orders if o.is_open) + 1
    cap = ctx.limits.max_open_orders
    if n > cap:
        raise _Fail(f"would be {n} open orders, limit {cap}")
    return f"{n} of {cap}"


def _duplicate_guard(ctx: _Ctx) -> str:
    window = ctx.limits.duplicate_window
    for o in ctx.broker.orders:
        if o.symbol == ctx.p.symbol and o.side is ctx.p.side and ctx.now - o.submitted_at < window:
            raise _Fail(f"{o.side} {o.symbol} order {o.client_order_id} within {window}")
    return f"none within {window}"


def _opposite_side_guard(ctx: _Ctx) -> str:
    for o in ctx.broker.orders:
        if o.is_open and o.symbol == ctx.p.symbol and o.side is not ctx.p.side:
            raise _Fail(f"open {o.side} order {o.client_order_id} on {o.symbol}")
    return "none"


# Order matters only for readability of the audit trail.
CHECKS: tuple[tuple[str, Callable[[_Ctx], str]], ...] = (
    ("kill_switch_clear", _kill_switch_clear),
    ("account_fresh", _account_fresh),
    ("positions_fresh", _positions_fresh),
    ("quote_fresh", _quote_fresh),
    ("asset_fresh", _asset_fresh),
    ("reconciliation_fresh", _reconciliation_fresh),
    ("calendar_current", _calendar_current),
    ("daily_loss_limit", _daily_loss),
    ("weekly_loss_limit", _weekly_loss),
    ("drawdown_limit", _drawdown),
    ("losing_streak_limit", _losing_streak),
    ("submit_failure_limit", _submit_failures),
    ("symbol_allowed", _symbol_allowed),
    ("limit_day_only", _limit_day_only),
    ("whole_shares", _whole_shares),
    ("max_shares_per_order", _max_shares),
    ("min_price", _min_price),
    ("price_collar", _price_collar),
    ("previous_close_band", _previous_close_band),
    ("trading_window", _trading_window),
    ("max_order_notional", _max_order_notional),
    ("long_only", _long_only),
    ("max_position", _max_position),
    ("max_gross_exposure", _max_gross_exposure),
    ("max_open_positions", _max_open_positions),
    ("settled_cash", _settled_cash),
    ("max_orders_per_day", _max_orders_per_day),
    ("max_orders_per_symbol_per_day", _max_orders_per_symbol),
    ("max_open_orders", _max_open_orders),
    ("duplicate_guard", _duplicate_guard),
    ("opposite_side_guard", _opposite_side_guard),
)

# Checks whose failure means the kill switch must be set (RISK_POLICY, Loss limits
# and Kill switch). A failure caused by missing input rejects but does not trip it.
KILL_SWITCH_CHECKS = frozenset(
    {
        "daily_loss_limit",
        "weekly_loss_limit",
        "drawdown_limit",
        "losing_streak_limit",
        "submit_failure_limit",
    }
)


def _run(name: str, check: Callable[[_Ctx], str], ctx: _Ctx) -> tuple[CheckResult, bool]:
    """Run one check. Returns the result and whether it is a kill-switch breach."""
    try:
        return CheckResult(name=name, passed=True, detail=check(ctx)), False
    except _MissingInputError as e:
        return CheckResult(name=name, passed=False, detail=f"missing input: {e.name}"), False
    except _Fail as e:
        return CheckResult(name=name, passed=False, detail=str(e)), name in KILL_SWITCH_CHECKS
    except Exception as e:  # fail closed on any bug inside a check
        detail = f"internal error: {type(e).__name__}"
        return CheckResult(name=name, passed=False, detail=detail), False


def assess(
    proposal: OrderProposal,
    inputs: RiskInputs,
    *,
    now: datetime,
    limits: RiskLimits = PAPER_LIMITS,
) -> RiskAssessment:
    """Judge one proposal. Approved only if every check passed."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    ctx = _Ctx(p=proposal, inputs=inputs, now=now, limits=limits)
    results: list[CheckResult] = []
    reasons: list[str] = []
    for name, check in CHECKS:
        result, breach = _run(name, check, ctx)
        results.append(result)
        if breach:
            reasons.append(f"{name}: {result.detail}")
    decision = RiskDecision(
        proposal_id=proposal.proposal_id,
        decided_at=now,
        approved=all(r.passed for r in results),
        checks=tuple(results),
    )
    return RiskAssessment(decision=decision, kill_switch_reasons=tuple(reasons))
