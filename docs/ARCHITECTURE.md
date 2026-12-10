# Architecture

> Status: Phase 5 (paper run). Expanded as Milestone 1 phases land.

## Overview
Proposal → deterministic risk engine → broker adapter → broker, with every step written to an append-only audit trail. The broker is the source of truth.

## Components
- `tradeplat.config`: env-only settings; `TRADING_MODE` is locked to `paper`.
- `tradeplat.logging`: JSON logs with secret redaction.
- `tradeplat.db`: SQLAlchemy Core engine (runtime `app` role).
- `tradeplat.api`: FastAPI; `/healthz`, `/readyz`.
- `tradeplat.domain`: pure value types for the order path (Phase 1). Frozen Pydantic models, `Decimal` only (floats rejected, not converted), UTC-aware timestamps.
- `tradeplat.audit`: append-only audit store, SQLAlchemy Core (Phase 1).
- `tradeplat.risk`: pure, fail-closed risk engine (Phase 2). See "Risk engine" below.
- `tradeplat.execution`: pipeline, reconciliation, kill switch (Phase 4).
- `tradeplat.brokers`: adapter interface, fake broker, Alpaca paper adapter (Phase 3). See "Broker adapters" below.
- `tradeplat.strategy`: pure, deterministic strategies that only propose (Phase 5). See "Strategies" below.
- `tradeplat.ai`: reserved for M2, empty.

## Order path
Domain types (Phase 1), in order:

1. `OrderProposal`: who proposed (`proposed_by`), symbol, side, quantity, limit price. `order_type` is always `limit`, `time_in_force` always `day`.
2. `RiskDecision`: one `CheckResult` per check. Fails closed: `approved=True` is only constructible with at least one check and every check passed.
3. `OrderRequest`: what a broker adapter may submit. Only built via `OrderRequest.from_approved(proposal, decision)`. `client_order_id` is the proposal id, so retries are idempotent at the broker.
4. `OrderUpdate`, `Fill`, `Position`: what the broker reports. `OrderStatus` is broker-neutral; adapters map onto it (Phase 3).

## Execution (Phase 4)
All platform state is read back from the audit trail (D-041); there is no mutable state table. `tradeplat.execution.ledger` gives fixed per-namespace "streams" for kill switch, reconciliation, equity marks and round trips; order events use the proposal id. One Postgres advisory lock serialises the steps below.

- **Pipeline** (`pipeline.handle_proposal`): audit `proposal.received` → read account, positions/orders, quote and today's session from the broker (a failed read is a missing input) and risk state from the ledger → `assess()` → audit `risk.decided` → set the kill switch if `kill_switch_reasons` is non-empty (D-029) → if approved, submit once; on error look the order up by `client_order_id` → audit `order.submitted` or `order.submit_failed`. Three consecutive failures set the switch.
- **Risk state** (`state.build_risk_state`): kill switch; last reconciliation (voided by a later mismatch); start-of-day, start-of-week and peak equity from `equity.marked`; submit-failure and losing-round-trip counts since the last operator clear (D-044).
- **Reconciliation** (`reconcile.reconcile`): broker snapshot, account and every tracked order vs the last pass plus orders sent since. Unknown orders, vanished orders, decreasing fills, short positions or a position change not explained by our fills are a mismatch (after one retry) → audit + kill switch. A pass records order updates, closed round trips (average-cost realised P&L), today's equity mark and the new baseline (D-047).
- **Kill switch** (`kill_switch`): default set; set audits first, then cancels open orders; operator-only clear after a fresh pass (D-042).
- **Operator CLI and worker** (`tradeplat.ops`): shell-only, no HTTP surface (D-048). `run --ask-to-arm` lets the human at the worker's terminal arm trading after the first passing reconciliation (D-049).

## Strategies (Phase 5)
A strategy is a pure function from a `MarketView` (session, quote, daily bars, account, positions and orders) to at most one `Intent`. It holds no broker handle and never reads the clock. `execution.strategy_runner.StrategyRunner` reads the inputs, calls the strategy, and turns an intent into an `OrderProposal` (`proposed_by=strategy:<name>`) that goes through `handle_proposal` like any other proposal, so the risk engine still decides. The runner skips while the kill switch is set or reconciliation is stale, and holds a rejected symbol back for 15 minutes. The worker runs it after each passing reconciliation.

`core_momentum` (default, D-055) combines two strategies in one runner, at most one proposal a minute: `core_hold` first (buy-and-hold about 50% of equity in SPY/QQQ/DIA/IWM, buys only), then `momentum` on its 30-stock watchlist with the core symbols in its `leave_alone` set, so its exits never sell the core. Each proposal records which strategy made it in `proposed_by`. The runner also runs `cash_sweep` (D-057): a sweep sell goes first (to free room), a sweep buy last (to park what is left in SGOV).

- `spy_trend` (D-050): SPY vs its 20-day average of daily closes, ±0.5% band; buy at the ask sized to min(1.5% of equity, $1,500), sell the whole position at the bid; 09:45 ET to 30 minutes before the close; at most one buy and one sell a day; nothing while an SPY order is open.
- `momentum` (D-053, the default in `scripts/paper-trade.sh`): the 30-stock watchlist in `tradeplat.strategy.universe` (D-058), intraday. Fast (3) vs slow (12) average of completed regular-hours 5-minute closes from the last 5 days (so an overnight gap counts), ±0.10% band; one order a minute, exits first, strongest entry next; buys sized to 90% of the policy's per-order cap; positions held overnight until the exit signal (D-056; `flatten_before_close` can restore an end-of-day sale); no entries in the last 30 minutes; 2 buys per symbol per day; 30 minutes before re-entering a sold symbol. Sizing and portfolio caps are read from `RiskLimits`, so they follow RISK_POLICY. `MomentumRunner` pauses only a rejected symbol for 15 minutes.
- Intraday bars come from `Broker.get_intraday_bars` (same Alpaca endpoint, `5Min`).
- Daily bars come from `Broker.get_daily_bars` (Alpaca `GET /v2/stocks/{symbol}/bars`, `1Day`, IEX, split-adjusted, D-051).

## Risk engine
`tradeplat.risk.assess(proposal, inputs, now=...)` returns a `RiskAssessment`: a `RiskDecision` plus `kill_switch_reasons`.

- **Inputs** (`RiskInputs`, all optional): `AccountSnapshot` (equity, settled cash, long market value), `BrokerSnapshot` (positions plus every order submitted today or still open), `Quote` (bid, ask, previous close), `Asset` (the broker's class, exchange, status, tradable flag and name for the symbol, D-058), `MarketSession` (today's open and close), `RiskState` (kill switch, last passing reconciliation, start-of-day/week and peak equity, losing streak, submit-failure count). Each snapshot carries `as_of`. Snapshot types live in `tradeplat.domain.market`; broker adapters build them in Phase 3.
- **Pure:** no I/O, no clock reads; the caller passes `now`. A source scan test forbids clock, file, env and randomness calls inside `tradeplat.risk`.
- **Fails closed:** a missing input, a stale input, an input stamped more than 2 s in the future, a quote or asset record for the wrong symbol, or an exception inside a check is a failed check.
- **Every check runs** (31 of them, listed in `CHECKS`), so the `risk.decided` audit event shows every reason, not just the first.
- **Kill switch:** the engine never changes state. Loss limits, the losing streak and submit failures fail their check *and* appear in `kill_switch_reasons`; the execution layer (Phase 4) sets the switch and audits it. Missing input rejects but does not trip the switch.
- **Limits** are `tradeplat.risk.limits.PAPER_LIMITS`, versioned code pinned value-by-value by `tests/test_risk_limits.py` against RISK_POLICY.
- **Time:** trading-day boundaries and the 09:35–15:55 window use America/New_York (`tzdata` is a dependency so containers do not rely on OS zone files). The window is the intersection of that wall-clock window and the broker calendar's open + 5 min to close − 5 min, so an early close ends entries at 12:55 and a wrong calendar cannot widen the window.

## Broker adapters
`tradeplat.brokers.base.Broker` is the interface the pipeline (Phase 4) will use: `get_account`, `get_broker_snapshot` (positions plus every order submitted today in New York time and every open order), `get_quote`, `get_asset`, `get_session`, `submit_order`, `get_order` (by `client_order_id`), `cancel_order`, `cancel_all_orders`. Each read returns the domain snapshot types the risk engine takes.

Error contract:
- `OrderRejected`: the broker refused the order (Alpaca 403 or 422).
- Any other `BrokerError` from `submit_order` means the outcome is unknown. The caller looks the order up by `client_order_id` (the proposal id), which also makes retries safe. Even after `OrderRejected` the caller looks it up, because a duplicate `client_order_id` may surface as a refusal.
- Reads raise `BrokerError` on any failure or unexpected value. The caller then passes "missing" to the risk engine, which rejects.

`FakeBroker` (`tradeplat.brokers.fake`) is in-memory and deterministic, with fill simulation and failure injection, including "accepted but the response was lost".

`AlpacaPaperBroker` (`tradeplat.brokers.alpaca`):
- **Paper only.** The trading URL is the constant `https://paper-api.alpaca.markets`. There is no parameter to change it, and a test checks that the live API host appears nowhere in `tradeplat.brokers`. Market data comes from `https://data.alpaca.markets` (`feed=iex` by default).
- **Credentials:** `SecretStr` from settings, unwrapped only into the `APCA-API-KEY-ID` / `APCA-API-SECRET-KEY` headers. Errors carry method, path, status and Alpaca's short message, never headers.
- **Decimal only:** responses are parsed with `json.loads(..., parse_float=Decimal)`, because Market Data prices are JSON numbers.
- **Fails closed** on a non-ACTIVE or blocked account, non-USD currency, non-equity positions or orders, non-limit or non-simple orders, notional orders, an order status we do not expect (`held`, `replaced`, `done_for_day`, ...), a crossed or zero quote, a full 500-order page, or any missing field.
- Field mapping and unverified details: D-035 to D-038.


Table `trading.audit_event`: `id` (identity, total order), `event_id` (uuid, unique), `occurred_at`, `recorded_at` (DB clock), `event_type`, `actor`, `correlation_id` (the proposal id on the order path), `payload` (jsonb object).

- Every event is an `AuditEvent`; `AuditEvent.of(...)` stores a domain model as JSON with `Decimal` as strings, so it round-trips exactly. Floats anywhere in a payload are rejected.
- `append_event(conn, event)` and `read_events(conn, correlation_id)` take a `Connection`, so an audit write commits or rolls back with the work it records.
- Event types: `proposal.received`, `risk.decided`, `order.submitted`, `order.submit_failed`, `order.updated`, `fill.received`, `reconciliation.passed`, `reconciliation.mismatch`, `kill_switch.set`, `kill_switch.cleared`.
- Append-only is enforced twice: privileges (see SECURITY) and triggers that reject UPDATE, DELETE and TRUNCATE for every role.

## Import boundary
Enforced by import-linter in CI:
- `domain`, `risk`, `execution`, `brokers`, `audit`, `ops` and `strategy` never import `anthropic`, `openai` or `tradeplat.ai`.
- `domain`, `risk` and `strategy` are pure: they never import `sqlalchemy`, `psycopg`, `fastapi`, `uvicorn`, HTTP clients, or `tradeplat.db`/`audit`/`api`/`brokers`/`execution`.

## Data store
Postgres (TimescaleDB image). Schema `trading`, owned by `owner`; runtime as `app`. See SECURITY.

## Deployment
Local `docker compose`: `db`, one-shot `migrate`, `api`.
