# Runbook

> Status: Phase 0 stub.

## Local setup
See README.

## Start and stop
- `docker compose up -d --wait`: db, migrations, API on 127.0.0.1:8000.
- `docker compose down` (add `-v` to delete the database volume).

## Health checks
- `GET /healthz`: process is alive.
- `GET /readyz`: 200 if the database answers, else 503.

## Migrations
`docker compose up migrate`, which runs as the `owner` role.

Never run `alembic downgrade` below `0002` on a database you care about: it drops the audit trail.

## Audit trail
- Read one order's history: `SELECT id, recorded_at, event_type, actor, payload FROM trading.audit_event WHERE correlation_id = '<proposal id>' ORDER BY id;`
- Rows cannot be changed or deleted, by design. A wrong event is corrected by appending a new event, never by editing.

## CI
Jobs: secret scan, lint/types/import boundary, tests (with Postgres), compose smoke test.

## Kill switch
_TBD (Phase 4)._

## Reconciliation mismatch
_TBD (Phase 4)._

## Incident response
_TBD._
