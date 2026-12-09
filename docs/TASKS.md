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
_To be broken into tickets._

## Owner to-dos
- [ ] Set RISK_POLICY limits before Phase 2.
- [ ] Confirm employer approval before any live trading (post-M1).
