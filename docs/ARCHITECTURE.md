# Architecture

> Status: Phase 1 (domain model and audit store). Expanded as Milestone 1 phases land.

## Overview
Proposal → deterministic risk engine → broker adapter → broker, with every step written to an append-only audit trail. The broker is the source of truth.

## Components
- `tradeplat.config`: env-only settings; `TRADING_MODE` is locked to `paper`.
- `tradeplat.logging`: JSON logs with secret redaction.
- `tradeplat.db`: SQLAlchemy Core engine (runtime `app` role).
- `tradeplat.api`: FastAPI; `/healthz`, `/readyz`.
- `tradeplat.domain`: pure value types for the order path (Phase 1). Frozen Pydantic models, `Decimal` only (floats rejected, not converted), UTC-aware timestamps.
- `tradeplat.audit`: append-only audit store, SQLAlchemy Core (Phase 1).
- `tradeplat.risk`: pure risk engine (Phase 2).
- `tradeplat.execution`: pipeline, reconciliation, kill switch (Phase 4).
- `tradeplat.brokers`: adapter interface, fake broker, Alpaca paper adapter (Phase 3).
- `tradeplat.ai`: reserved for M2, empty.

## Order path
Domain types (Phase 1), in order:

1. `OrderProposal`: who proposed (`proposed_by`), symbol, side, quantity, limit price. `order_type` is always `limit`, `time_in_force` always `day`.
2. `RiskDecision`: one `CheckResult` per check. Fails closed: `approved=True` is only constructible with at least one check and every check passed.
3. `OrderRequest`: what a broker adapter may submit. Only built via `OrderRequest.from_approved(proposal, decision)`. `client_order_id` is the proposal id, so retries are idempotent at the broker.
4. `OrderUpdate`, `Fill`, `Position`: what the broker reports. `OrderStatus` is broker-neutral; adapters map onto it (Phase 3).

Wiring (risk engine, adapters, pipeline) lands in Phases 2–4.

## Audit trail
Table `trading.audit_event`: `id` (identity, total order), `event_id` (uuid, unique), `occurred_at`, `recorded_at` (DB clock), `event_type`, `actor`, `correlation_id` (the proposal id on the order path), `payload` (jsonb object).

- Every event is an `AuditEvent`; `AuditEvent.of(...)` stores a domain model as JSON with `Decimal` as strings, so it round-trips exactly. Floats anywhere in a payload are rejected.
- `append_event(conn, event)` and `read_events(conn, correlation_id)` take a `Connection`, so an audit write commits or rolls back with the work it records.
- Event types: `proposal.received`, `risk.decided`, `order.submitted`, `order.submit_failed`, `order.updated`, `fill.received`, `reconciliation.passed`, `reconciliation.mismatch`, `kill_switch.set`, `kill_switch.cleared`.
- Append-only is enforced twice: privileges (see SECURITY) and triggers that reject UPDATE, DELETE and TRUNCATE for every role.

## Import boundary
Enforced by import-linter in CI:
- `domain`, `risk`, `execution`, `brokers` and `audit` never import `anthropic`, `openai` or `tradeplat.ai`.
- `domain` and `risk` are pure: they never import `sqlalchemy`, `psycopg`, `fastapi`, `uvicorn`, HTTP clients, or `tradeplat.db`/`audit`/`api`/`brokers`/`execution`.

## Data store
Postgres (TimescaleDB image). Schema `trading`, owned by `owner`; runtime as `app`. See SECURITY.

## Deployment
Local `docker compose`: `db`, one-shot `migrate`, `api`.
