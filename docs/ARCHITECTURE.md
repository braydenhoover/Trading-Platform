# Architecture

> Status: Phase 0 stub. Expanded as Milestone 1 phases land.

## Overview
Proposal → deterministic risk engine → broker adapter → broker, with every step written to an append-only audit trail. The broker is the source of truth.

## Components
- `tradeplat.config`: env-only settings; `TRADING_MODE` is locked to `paper`.
- `tradeplat.logging`: JSON logs with secret redaction.
- `tradeplat.db`: SQLAlchemy Core engine (runtime `app` role).
- `tradeplat.api`: FastAPI; `/healthz`, `/readyz`.
- `tradeplat.risk`: pure risk engine (Phase 2).
- `tradeplat.execution`: pipeline, reconciliation, kill switch (Phase 4).
- `tradeplat.brokers`: adapter interface, fake broker, Alpaca paper adapter (Phase 3).
- `tradeplat.ai`: reserved for M2, empty.

## Order path
_TBD (Phases 1–4)._

## Import boundary
`risk`, `execution` and `brokers` never import `anthropic`, `openai` or `tradeplat.ai`. Enforced by import-linter in CI.

## Data store
Postgres (TimescaleDB image). Schema `trading`, owned by `owner`; runtime as `app`. See SECURITY.

## Deployment
Local `docker compose`: `db`, one-shot `migrate`, `api`.
