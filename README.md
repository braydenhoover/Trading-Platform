# Trading Platform

Personal autonomous trading platform. Milestone 1: Alpaca **paper** trading behind a deterministic risk engine. See `CLAUDE.md` for rules and scope.

> Status: Phase 0 (skeleton and guardrails). Full docs arrive in P0-7.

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

Never commit `.env` or anything under `secrets/`.
