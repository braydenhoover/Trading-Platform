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
