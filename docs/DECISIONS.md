# Decisions

Format: date, decision, why, consequences.

## From CLAUDE.md (standing)
- **D-001 Paper only in M1.** `TRADING_MODE` accepts only `paper`. Live is blocked until the owner confirms employer approval.
- **D-002 AI proposes, risk engine decides.** AI has no brokerage access; only the risk engine's approved orders reach a broker adapter.
- **D-003 Broker is source of truth.** Any reconciliation mismatch sets the kill switch.
- **D-004 Limit orders, regular hours only.**
- **D-005 Pure, fail-closed risk engine.** No I/O; missing or stale input means reject.
- **D-006 Append-only audit**, enforced by DB privileges (`app` has no UPDATE or DELETE).
- **D-007 `Decimal` for money and quantities** in the order path.
- **D-008 Stack:** Python 3.12, uv, FastAPI, Pydantic v2, SQLAlchemy 2.0 Core (not ORM), Alembic, structlog, Postgres on TimescaleDB.

## Phase 0
- **2026-12-09 D-009 Default `app` privileges are SELECT + INSERT only.** UPDATE/DELETE must be granted per table in its migration. Fails closed and keeps the audit table append-only by default.
- **2026-12-09 D-010 Role setup is a shell init script** (`docker/postgres/init-roles.sh`), not `init.sql`, so passwords come from the environment. CI runs the same script.
- **2026-12-09 D-011 Extensions are created at init (superuser),** not in migrations, because `owner` is not a superuser.
- **2026-12-09 D-012 Guard tests fail, not skip,** when their tool is missing (gitleaks) or, under `REQUIRE_INTEGRATION=1` in CI, when the DB is missing.
- **2026-12-09 D-013 `tradeplat.ai` exists as an empty reserved package** so import-linter can forbid it now. No AI code in M1.
- **2026-12-09 D-014 Pin images and tools:** TimescaleDB `2.32.2-pg17`, gitleaks `8.30.1`, CI actions pinned to SHAs.
- **2026-12-09 D-015 No custom Alpaca gitleaks rule yet.** The key format will be verified against Alpaca docs in Phase 3 rather than guessed.

## Phase 1
- **2026-12-09 D-016 Floats are rejected, not converted,** in every money and quantity field and anywhere in an audit payload. `Decimal("0.1")` and `"0.1"` are accepted; `0.1` raises. JSON numbers with a fraction count as floats.
- **2026-12-09 D-017 Domain models are frozen Pydantic models** in a pure `tradeplat.domain` package, guarded by an import-linter purity contract shared with `tradeplat.risk`.
- **2026-12-09 D-018 `OrderRequest` only from an approved `RiskDecision`.** An approved decision cannot exist without at least one check, all passed. `client_order_id` = proposal id (deterministic, idempotent retries). Alpaca's `client_order_id` limits are to be verified in Phase 3.
- **2026-12-09 D-019 One audit table, generic jsonb payload,** keyed by `correlation_id`. No per-event tables. Payload shape comes from the domain model that produced it.
- **2026-12-09 D-020 Append-only twice over:** `app` gets SELECT plus column-level INSERT (cannot set `id` or `recorded_at`); triggers block UPDATE, DELETE, TRUNCATE for every role, including `owner` and superuser.
- **2026-12-09 D-021 Audit table is a plain table, not a hypertable.** Volume is tiny in M1; hypertables complicate unique keys. Revisit if needed.
- **2026-12-09 D-022 No hash chain on audit rows yet.** Privileges plus triggers cover M1. A hash chain would add tamper evidence against the `owner` role; deferred until there is a reason.
- **2026-12-09 D-023 Price tick sizes and fractional shares are not enforced in the domain.** They are broker or policy rules (Phase 2/3), not shape rules, and are not yet verified against Alpaca docs.

## Risk policy
- **2026-12-09 D-024 Recommended paper-trading limits adopted as RISK_POLICY defaults** (drafted by Claude at the owner's request, approved by the owner 2026-12-09): allowlist of 10 liquid names, long only, whole shares, no margin; order ≤ min(2% equity, $2,000); position ≤ min(10% equity, $10,000); gross ≤ 50%; ±1% price collar; 09:35–15:55 ET; daily/weekly/peak loss limits of 2%/5%/10% set the kill switch; fail closed on stale quotes (5 s), snapshots (60 s) or reconciliation (5 min).
- **2026-12-09 D-025 Kill switch never liquidates and starts set.** It blocks new orders and cancels open ones; flattening and clearing are operator actions.
- **2026-12-09 D-026 Limits live in versioned repo config, not runtime settings.** Loosening needs owner approval on the PR.

## Working agreement
- **2026-12-09 D-027 No plan sign-off; merge on green CI.** The owner's standing rule: Claude proceeds without waiting for plan approval and merges PRs once CI is green. Changes to live trading, secrets, RISK_POLICY or SECURITY still need the owner's explicit approval first.

## Phase 2
- **2026-12-09 D-028 Risk limits are a frozen Pydantic model in `tradeplat.risk.limits`,** pinned by a test that lists every value. Satisfies D-026 ("versioned repo config") without a file loader inside a pure package.
- **2026-12-09 D-029 The engine reports kill-switch reasons; it does not set the switch.** Keeps the engine pure. Phase 4 must set the switch whenever `kill_switch_reasons` is non-empty and audit it.
- **2026-12-09 D-030 Every check runs and is recorded,** even after a failure. Exceptions inside a check fail that check ("internal error") instead of propagating.
- **2026-12-09 D-031 Interpretations of RISK_POLICY wording** (none loosen it): loss limits trip at or below the threshold; "reference price" is the quote midpoint; the trading window is the intersection of 09:35–15:55 ET and the calendar's open + 5 min / close − 5 min; position size values held shares at the reference price and counts open buys at their limit; gross exposure is broker long market value plus open buys plus the new order; open-positions count includes symbols with open buys; settled cash must cover open buys plus the new order; order counts use the New York calendar day; the max-order-notional cap applies to sells too (superseded by D-034); buy-only caps (position, gross, open positions, cash) do not apply to sells; inputs stamped more than 2 s in the future are rejected (clock-skew tolerance, new).
- **2026-12-09 D-032 Field mapping to Alpaca is not assumed.** Which Alpaca fields give settled cash, long market value, previous close and the session calendar is verified in Phase 3 against docs and recorded fixtures.
- **2026-12-09 D-033 `tzdata` added as a runtime dependency** so America/New_York resolves identically in slim containers and CI.
- **2026-12-09 D-034 Sells that reduce a held position are exempt from the max order notional and the per-symbol daily order limit** (RISK_POLICY change; loosening, approved by the owner 2026-12-09). Why: those caps stop risk piling up, and a long-only sell can only reduce it; without the exemption a full exit could take two days. A sell still may not exceed shares held minus open sells, and every other rule (kill switch, window, freshness, collar, max shares, daily and open-order caps, duplicate and opposite-side guards) still applies. Buys keep every limit.

## Phase 3
- **2026-12-09 D-035 Alpaca field meanings come from Alpaca's published OpenAPI specs** (Trading API v2.0.1, Market Data API v1.1, fetched 2026-12-09; hashes in `backend/tests/fixtures/alpaca/README.md`). Fixtures are doc-derived until P3-6 records real ones.
- **2026-12-09 D-036 Settled cash = min(`cash`, `non_marginable_buying_power`).** Alpaca has no settled-cash field. The lower of the two is the conservative stand-in for RISK_POLICY's "settled cash, no margin". Paper accounts are margin accounts by default; the engine never uses `buying_power`.
- **2026-12-09 D-037 Unverified Alpaca details, to confirm in P3-6:** `GET /v2/orders:by_client_order_id` returns 404 for an unknown id (spec documents only 200); `/v2/calendar` accepts plain `YYYY-MM-DD` for `start`/`end` (spec says date-time); `submitted_at` may be null before routing (we fall back to `created_at`); a duplicate `client_order_id` is refused with 422 (we look the order up either way); short positions report `side: short` (we negate the absolute quantity either way).
- **2026-12-09 D-038 Unexpected broker states fail closed.** Any order status outside pending_new, new, accepted, partially_filled, filled, pending_cancel, canceled, expired and rejected makes the read fail, so the risk engine rejects until a human looks. That includes `done_for_day`, which may block trading for the rest of a day if it ever appears.
- **2026-12-09 D-039 HTTP client is `httpx2`** (Pydantic's continuation of httpx, module `httpx2`), moved from dev to runtime dependencies. Sync client, 10 s timeout, no automatic retries; retry policy belongs to the Phase 4 pipeline.
- **2026-12-09 D-040 Market data feed defaults to IEX** (the free feed). IEX quotes are top of book on one venue and can be wider than the consolidated quote, which only makes the 1% collar stricter.
- **2026-12-09 D-041 Platform state lives only in the audit trail.** Kill switch, last reconciliation, equity marks and round trips are read back from `trading.audit_event` (fixed per-namespace correlation ids, "streams"). No mutable state table, so the `app` role keeps SELECT + INSERT only, and the state cannot drift from its own history.
- **2026-12-09 D-042 Kill switch details.** No record means set. Setting writes the event first, then cancels open orders and audits the cancel outcome; positions are never touched. Setting an already-set switch is audited again (each trigger is traceable). Clearing needs actor `operator`, a reason, and a passing reconciliation that is newer than the set and within the 5-minute freshness limit.
- **2026-12-09 D-043 One Postgres advisory lock** serialises order submission, reconciliation and kill-switch changes, so a switch set during a submission cannot miss the order it should cancel.
- **2026-12-09 D-044 Risk state from the ledger.** Start-of-day, start-of-week and peak equity come from `equity.marked` events (broker equity at the previous close, recorded by reconciliation, P4-4): today's mark, the first mark of the ISO week, and the highest mark. A missing mark is a missing input, so the engine rejects. Submit-failure and losing-round-trip counters count only events after the latest operator clear; the clear is the human review that resets them.
- **2026-12-09 D-045 Pipeline submits once, never retries.** A failed submit is looked up by `client_order_id`; found means submitted (`found_by_lookup`), not found means failed, and a failed lookup is audited as outcome `unknown` for reconciliation to settle. Each proposal id is judged once (a replay raises). Broker read failures become missing inputs.
- **2026-12-09 D-046 Start-of-day equity is the broker's previous-close equity** (Alpaca `last_equity`, "equity as of previous trading day at 16:00 ET" per the published spec; confirm in P3-6). Recorded once per New York date as `equity.marked` by the first passing reconciliation. A missing `last_equity` fails the account read (fail closed). Days the platform did not run leave no mark, so the peak only covers days it observed.
- **2026-12-09 D-047 Reconciliation rules.** Ours = an approved `risk.decided` for the order id. Tracked = orders open at the last pass, orders sent since, and every order in the snapshot; each is looked up with `get_order`. A mismatch must repeat on one immediate retry before it counts. The first ever run, and an operator `--rebaseline`, accept the broker's positions without comparing (broker is source of truth); the first run still rejects unknown orders. Round-trip P&L is average-cost realised P&L, accumulated across partial exits; within one window buys are assumed to precede sells. A broker outage is `unavailable`, not a mismatch. A pass while the switch is set cancels any open orders again.
- **2026-12-09 D-048 Operator controls are shell-only.** Arm, disarm, reconcile, re-baseline and propose are `python -m tradeplat.ops` commands, audited as `operator`. No HTTP endpoint, because the M1 API has no authentication. `tradeplat.ops` joins the no-AI import contract.
- **2026-12-09 D-047 P3-6 result.** The owner's probe run against the paper account passed. Confirmed from D-037: `/v2/calendar` accepts `YYYY-MM-DD`; an unknown `client_order_id` returns 404; the account fields mapped in D-036/D-046 are present. Still open, checked during the Phase 5 run: duplicate `client_order_id` status, null `submitted_at`, short-position sign. The paper account is a margin account (multiplier 4). That changes nothing: the engine sizes buys only against min(`cash`, `non_marginable_buying_power`) and never reads `buying_power`, so margin is never used.
