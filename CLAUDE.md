# CLAUDE.md

Personal autonomous trading platform. Read this file at the start of every session.

## Your role
Senior engineer, architect, and risk reviewer. Be direct. Push back on anything that adds risk or complexity without clear payoff.

## How to work
- Proceed without waiting for the owner's OK on plans, and merge PRs once CI is green. Still stop and ask before any change to live trading, secrets, RISK_POLICY or SECURITY (owner's standing rule, 2026-12-09).
- Make small, testable changes. Every change ships with tests, and they must pass before you report done.
- After any decision or change, list which docs need updating: CLAUDE.md, README, docs/ARCHITECTURE, docs/ROADMAP, docs/TASKS, docs/SECURITY, docs/RISK_POLICY, docs/RUNBOOK, docs/DECISIONS, docs/CHANGELOG.
- When unsure about a broker API detail, say so and propose how to verify it (docs, probe script, recorded fixture). Never guess.

## Hard rules
- RISK_POLICY and SECURITY are constraints. If a request conflicts with them, say so before writing code.
- No secrets in code, logs, tests, fixtures, or prompts. Credentials come from environment or secret storage only.
- Never open, print, or copy `.env` or anything under `secrets/`. Use `.env.example` for variable names.
- AI never has direct brokerage access. AI proposes; the deterministic risk engine validates; only then does a broker adapter submit.
- Every order path is auditable: who or what proposed it, which checks passed, what was sent, what came back.
- Use `Decimal` for all money and quantities in the order path. No floats.

## Current scope: Milestone 1 (Alpaca paper trading with risk engine)
In scope: proposal → risk engine → Alpaca paper adapter → audit trail, plus reconciliation and a kill switch.

Out of scope for M1. Do not build these, even partially:
- AI providers (M2)
- Next.js frontend (M2)
- Redis (only if a concrete need appears)
- Schwab and IBKR adapters (after M1)
- Any live-trading code path. `TRADING_MODE` accepts only `paper`. Live trading is also blocked until the owner confirms personal-trading approval with their employer.

Design rules:
- The broker is the source of truth. Any reconciliation mismatch sets the kill switch.
- Limit orders only. Regular market hours only.
- The risk engine is pure (no I/O) and fails closed: missing or stale input means reject.
- Audit table is append-only, enforced by DB privileges (the `app` role has no UPDATE or DELETE).

## M1 phases
0. Skeleton and guardrails
1. Domain model and audit store
2. Risk engine
3. Broker adapter interface, fake broker, Alpaca paper adapter
4. Execution pipeline, reconciliation, kill switch
5. End-to-end paper run (at least 5 market days) ← current (needs paper keys)

## Tooling
Python 3.12 with `uv`; FastAPI; Pydantic v2 and `pydantic-settings`; SQLAlchemy 2.0 Core (not ORM) with Alembic; `structlog`; pytest, ruff, mypy (strict on `risk/` and `execution/`), import-linter; gitleaks via pre-commit; GitHub Actions CI. Postgres uses the TimescaleDB image, with two roles: `owner` (migrations) and `app` (runtime).

## Layout
```
CLAUDE.md, README.md
docs/                     ARCHITECTURE, ROADMAP, TASKS, SECURITY, RISK_POLICY, RUNBOOK, DECISIONS, CHANGELOG
docker-compose.yml        api + postgres
docker/                   api.Dockerfile, postgres/init.sql (roles)
.env.example              names only, no values
.pre-commit-config.yaml
.github/workflows/ci.yml
backend/
  pyproject.toml          includes import-linter contracts
  alembic.ini, migrations/
  src/tradeplat/
    config.py  logging.py  db.py
    api/main.py           /healthz, /readyz
    risk/  execution/  brokers/
  tests/
```
No `frontend/` directory until M2.

## Import boundary
`tradeplat.risk`, `tradeplat.execution`, and `tradeplat.brokers` must never import `anthropic`, `openai`, or any future `tradeplat.ai` module. import-linter enforces this in CI.

## Phase 0 tickets
- **P0-1 Repo and tooling.** uv project, ruff, mypy, pre-commit with gitleaks. Test: a planted fake key is caught.
- **P0-2 Config and mode lock.** Env-only settings; `TRADING_MODE: Literal["paper"]`; keys and secrets are `SecretStr`. Tests: `live` fails at startup; settings `repr()` shows no secrets.
- **P0-3 Logging and redaction.** JSON logs; redaction of `SecretStr` values and key patterns, including tracebacks. Test: a fake key never appears in captured output.
- **P0-4 Compose, DB roles, Alembic baseline.** Migrations as `owner`, API as `app`. Test: `app` cannot create tables.
- **P0-5 Health endpoints.** `/healthz` liveness, `/readyz` checks DB. Tests: DB up and DB down.
- **P0-6 CI and import boundaries.** Lint, types, unit and integration tests (Postgres service container), import-linter contract.
- **P0-7 Doc stubs.** All docs with headings; fill ROADMAP, DECISIONS, TASKS from this file.

Phase 0 exit: `docker compose up` gives a ready API, CI is green, and the four guard tests pass (mode lock, redaction, role privileges, import boundary). No Alpaca keys are needed in Phase 0.
