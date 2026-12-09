# Changelog

## Unreleased: Working agreement
- CLAUDE.md: proceed without plan sign-off and merge on green CI; still ask on live trading, secrets, RISK_POLICY, SECURITY (D-027).

## Unreleased: Risk policy
- Recommended conservative paper-trading limits in RISK_POLICY, approved by the owner.

## Milestone 1, Phase 1
- P1-1: pure `tradeplat.domain` model (proposal, risk decision, order request, order update, fill, position), Decimal only.
- P1-2: migration 0002, append-only `trading.audit_event` (privileges and triggers).
- P1-3: `tradeplat.audit` store: `append_event`, `read_events`.
- P1-4: import-linter purity contract for `domain` and `risk`; `domain` and `audit` join the no-AI contract.
- P1-5: docs.

## Milestone 1, Phase 0
- P0-1: uv project, ruff, mypy, pre-commit with gitleaks; planted-key guard test.
- P0-2: env-only settings; `TRADING_MODE` locked to `paper`; secrets as `SecretStr`.
- P0-3: JSON logging with secret redaction, including tracebacks.
- P0-4: docker compose, `owner` and `app` DB roles, Alembic baseline.
- P0-5: `/healthz` and `/readyz`.
- P0-6: GitHub Actions CI and the import-linter boundary.
- P0-7: docs.
