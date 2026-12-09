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
