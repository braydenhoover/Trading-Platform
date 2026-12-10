# Tasks

## Phase 0: Skeleton and guardrails
- [x] **P0-1 Repo and tooling.** uv project, ruff, mypy, pre-commit with gitleaks. Test: a planted fake key is caught. (PR #1)
- [x] **P0-2 Config and mode lock.** Env-only settings; `TRADING_MODE: Literal["paper"]`; keys and secrets are `SecretStr`. Tests: `live` fails at startup; settings `repr()` shows no secrets. (PR #2)
- [x] **P0-3 Logging and redaction.** JSON logs; redaction of `SecretStr` values and key patterns, including tracebacks. Test: a fake key never appears in captured output. (PR #3)
- [x] **P0-4 Compose, DB roles, Alembic baseline.** Migrations as `owner`, API as `app`. Test: `app` cannot create tables. (PR #4)
- [x] **P0-5 Health endpoints.** `/healthz` liveness, `/readyz` checks DB. Tests: DB up and DB down. (PR #5)
- [x] **P0-6 CI and import boundaries.** Lint, types, unit and integration tests (Postgres service container), import-linter contract. (PR #6)
- [x] **P0-7 Doc stubs.** All docs with headings; fill ROADMAP, DECISIONS, TASKS from CLAUDE.md.

Phase 0 exit: `docker compose up` gives a ready API, CI is green, and the four guard tests pass (mode lock, redaction, role privileges, import boundary).

## Phase 1: Domain model and audit store
- [x] **P1-1 Domain model.** Proposal, risk decision, order request, order update, fill, position. Decimal only, UTC-aware timestamps, limit/day only. Tests: floats, NaN/Inf, non-positive values, naive timestamps rejected; approval fails closed; order request only from an approved decision.
- [x] **P1-2 Audit table migration.** `trading.audit_event`; `app` SELECT + column-level INSERT; triggers block UPDATE/DELETE/TRUNCATE. Tests: `app` cannot mutate or drop; `owner` blocked by trigger; `app` cannot set `id` or `recorded_at`.
- [x] **P1-3 Audit store.** `append_event` and `read_events` on a caller's connection. Tests: full proposal → decision → request story round-trips exactly; rollback drops the audit row; floats in payloads rejected; Core table matches migration.
- [x] **P1-4 Import boundaries.** `domain` and `audit` join the no-AI contract; new purity contract for `domain` and `risk`. Tests: planted imports break each contract.
- [x] **P1-5 Docs.**

Phase 1 exit: CI green; the audit guard tests (append-only for app and owner) and the domain guard tests (no floats, fail-closed approval) pass.

## Phase 2: Risk engine
- [x] **P2-1 Limits as versioned code.** `RiskLimits` / `PAPER_LIMITS` mirror RISK_POLICY. Test: every value pinned; floats rejected; immutable.
- [x] **P2-2 Snapshot types.** `Quote`, `AccountSnapshot`, `BrokerSnapshot`, `OrderActivity`, `MarketSession` in `tradeplat.domain.market`. Tests: crossed quotes, floats, naive timestamps, overfills, duplicates rejected.
- [x] **P2-3 Engine.** `assess()` runs 30 checks covering every RISK_POLICY rule; returns kill-switch reasons. Tests: baseline passes; each limit at and past its boundary; missing, stale and future inputs reject; a bug in a check rejects; DST and early close; New York day boundary.
- [x] **P2-4 Purity guard.** Source scan forbids clock, file, env, randomness and logging in `tradeplat.risk`, on top of import-linter.
- [x] **P2-5 Docs.**

Phase 2 exit: CI green; every RISK_POLICY rule has a check and a boundary test.

## Phase 3: Broker adapters
- [x] **P3-1 Interface.** `Broker` protocol and error contract (`OrderRejected` vs unknown outcome).
- [x] **P3-2 Fake broker.** In-memory, deterministic, fills and failure injection. Tests: idempotent `client_order_id`, lost submit response, long-only sells, proposal → risk engine → submit → fill.
- [x] **P3-3 Alpaca paper adapter.** Paper URL constant, `SecretStr` headers, Decimal parsing, fail-closed mapping. Tests: every endpoint against doc-derived fixtures over a mock transport (no network); auth, refusal, timeout and 5xx paths; no live host in the package.
- [x] **P3-4 Purity gap closed.** `httpx2` (the HTTP client's actual module name) added to the purity contract; it was only blocking `httpx`.
- [x] **P3-5 Docs.**
- [x] **P3-6 Verify against the paper account.** Owner ran the read-only probe on 2026-12-09: all checks passed (account, positions and orders, SPY quote, calendar with `YYYY-MM-DD` dates consistent with the clock, 404 for an unknown `client_order_id`). Account reports margin multiplier 4; the engine still uses only settled cash (D-036). Not checkable read-only, left to the Phase 5 run: duplicate `client_order_id` status, null `submitted_at`, short-position sign. Doc-derived fixtures stay; record real ones with `--record` during Phase 5.

Phase 3 exit: CI green; the adapter reads the real paper account (P3-6). Done 2026-12-09.

## Phase 4: Execution pipeline, reconciliation, kill switch
- [x] **P4-1 Ledger.** Platform state is derived from the audit trail (no second, mutable store). Fixed streams per namespace; Postgres and in-memory implementations; a re-entrant Postgres advisory lock serialises submission, reconciliation and kill-switch changes. Migration 0003 indexes `event_type`. Tests: Postgres and in-memory agree; the lock excludes other sessions.
- [x] **P4-2 Kill switch.** Set by default when no record exists; set is audited before open orders are cancelled; positions are never touched; clear is operator-only, needs a reason and a passing reconciliation that is newer than the set and at most 5 minutes old. Tests: each refusal; cancel failure still leaves it set.
- [x] **P4-3 Execution pipeline.** Proposal → risk inputs from the broker and ledger → `assess()` → audit → submit. Kill-switch reasons set the switch (D-029). Unknown submit outcomes are looked up by `client_order_id`. Three consecutive submit failures set the switch. Tests: full audit story; default-set switch rejects; each failed broker read fails closed; loss limit sets the switch and cancels orders; lost response found by lookup; refused and unknown outcomes; three failures set the switch; success and clear reset the count; equity baselines and losing streak from the ledger.
- [x] **P4-4 Reconciliation.** Broker vs our record of orders and fills; any mismatch sets the switch. Records order updates, start-of-day equity marks and closed round trips (for the loss limits). Tests: baseline and equity mark; fills pass; unknown order, rejected-id order, unexplained position, short, vanished order each mismatch; yesterday's order looked up; racing fill absorbed by the retry; outage is not a mismatch; round-trip P&L; five losing round trips trip the switch; pass while set cancels; operator re-baseline.
- [x] **P4-5 Operator CLI and worker.** `kill-switch status|set|clear`, `reconcile [--rebaseline]`, `propose`, and `run` (sets the switch at startup, reconciles every 60 s, survives a crashing run). `AccountSnapshot.previous_close_equity` from Alpaca `last_equity`.
- [x] **P4-6 Docs.**

Phase 4 exit: CI green; an end-to-end test drives proposal → risk → fake broker → fill → reconciliation, and every kill-switch trigger in RISK_POLICY has a test.

## Phase 5: End-to-end paper run
- [x] **P5-1 Starter strategy.** Pure `spy_trend` (D-050) and daily bars (D-051). Tests: entry and exit at the band edges, sizing inside the order cap, window and early close, open orders block, one buy and one sell a day, stale or wide quotes, too few or old bars, never shorts or adds, sub-penny rounding; bars mapping fails closed; probe catches weekend-dated bars.
- [x] **P5-2 Strategy runner and worker.** Proposes only through the pipeline; quiet while the switch is set or reconciliation is stale; 15-minute cooldown after a rejection; arm at the worker prompt (D-049). Tests: audited proposal from `strategy:spy_trend`, full buy-then-sell round trip through the fake broker, no arming without `yes`, restart disarms, trip is reported.
- [x] **P5-3 Start script.** `scripts/paper-trade.sh`. Tests: refuses without keys or Docker, never prints keys.
- [x] **P5-6 Keys in the macOS Keychain.** `--save-keys` and Keychain lookup in the start script (D-052). Tests: keys read through a fake `security` and never printed; environment wins; save prompts via `-w` with no key argument; no Keychain refuses.
- [x] **P5-7 Active momentum strategy.** D-053. Tests: buys the strongest rising symbol inside the order cap, exits first, flattens before the close, no late entries, needs 12 completed bars today, forming bar ignored, open orders and pauses block one symbol, 2 buys a day, 30-minute re-entry wait, stale or wide quotes, every portfolio cap pre-checked; runner pauses only the rejected symbol and survives one missing quote; intraday bars mapping fails closed.
- [x] **P5-8 Hold overnight.** D-056. Tests: no sale at the close by default, weak exits still happen late, optional flatten still works, an overnight position gets a signal at 09:45 including the gap, extended-hours and old bars ignored, full carry through a worker restart (startup set, reconcile with the carried position, arm, exit).
- [ ] **P5-5 Run at least 5 market days** (owner). Record real fixtures with the probe's `--record` during the run; check the still-open D-037 items (duplicate `client_order_id` status, null `submitted_at`).

## Owner to-dos
- [x] Approve the recommended RISK_POLICY limits before Phase 2. (PR #9)
- [ ] Confirm employer approval before any live trading (post-M1).
- [x] SECURITY records that operator controls are shell-only (D-048, approved 2026-12-09).
- [x] Create Alpaca paper keys and put them in your local environment (never in the repo or chat) so P3-6 can run.
