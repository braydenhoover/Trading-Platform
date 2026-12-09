# Trading Platform

Personal autonomous trading platform. Milestone 1: Alpaca **paper** trading behind a deterministic risk engine. See `CLAUDE.md` for rules and scope.

> Status: Phase 1 (domain model and audit store). Docs: [Architecture](docs/ARCHITECTURE.md) · [Roadmap](docs/ROADMAP.md) · [Tasks](docs/TASKS.md) · [Security](docs/SECURITY.md) · [Risk policy](docs/RISK_POLICY.md) · [Runbook](docs/RUNBOOK.md) · [Decisions](docs/DECISIONS.md) · [Changelog](docs/CHANGELOG.md)

## Prerequisites
- [uv](https://docs.astral.sh/uv/) (installs Python 3.12 for you)
- [gitleaks](https://github.com/gitleaks/gitleaks) v8.30+ on `PATH` (the secret-scanning guard test fails without it)
- [pre-commit](https://pre-commit.com/): `uv tool install pre-commit`

## Setup
```sh
cd backend
uv sync
pre-commit install          # from repo root; enables gitleaks + ruff on every commit
```

## Checks
```sh
cd backend
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest
```

## Local database (Docker)
Set `POSTGRES_PASSWORD`, `OWNER_DB_PASSWORD`, and `APP_DB_PASSWORD` in your shell (or a local, git-ignored `.env` that only Compose reads). Use URL-safe characters.

```sh
docker compose up -d db          # TimescaleDB; creates the owner and app roles on first start
docker compose up migrate        # alembic upgrade head, as the owner role
docker compose up -d --wait      # db + migrate + API on http://127.0.0.1:8000 (/healthz, /readyz)
```

Integration tests need the database and the two DSNs:
```sh
export DATABASE_URL=postgresql+psycopg://app:$APP_DB_PASSWORD@127.0.0.1:5432/trading
export MIGRATIONS_DATABASE_URL=postgresql+psycopg://owner:$OWNER_DB_PASSWORD@127.0.0.1:5432/trading
cd backend && uv run pytest
```
Without them, integration tests skip. With `REQUIRE_INTEGRATION=1` (CI) they fail instead.

Never commit `.env` or anything under `secrets/`.
