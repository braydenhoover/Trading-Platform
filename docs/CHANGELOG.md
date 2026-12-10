# Changelog

## Unreleased: Cash sweep
- SGOV with its own 35% / $35,000 position cap (D-057, owner-approved); `cash_sweep` strategy parks spare cash in SGOV and sells it to fund trades, run by `core_momentum`.

## Unreleased: Overnight holding
- `momentum` holds positions overnight and exits on its own signal (D-056); signal uses regular-hours bars from the last 5 days; intraday bars `limit` 10,000.
## Unreleased: Instrument universe
- RISK_POLICY (D-058, owner-approved): the 10-symbol allowlist is replaced by a major-exchange rule. The risk engine reads each symbol's asset record from the broker (`Broker.get_asset`, Alpaca `GET /v2/assets/{symbol}`) and accepts active, tradable US stocks and ETFs on NYSE, Nasdaq, NYSE Arca, NYSE American and Cboe BZX, excluding leveraged/inverse funds and other non-plain shares by name. New `asset_fresh` check (60 s).
- Momentum scans a 30-stock watchlist of large US companies (was the six single stocks on the allowlist).
- The probe checks asset records for SPY and AAPL.

## Unreleased: Long-term core
- `core_hold` strategy and `core_momentum` runner (D-055): about half the account held long-term in SPY/QQQ/DIA/IWM; momentum leaves those alone and trades the other six stocks. `scripts/paper-trade.sh` runs `core_momentum` by default.

## Unreleased: Fix
- Alpaca market data: whole-number prices (JSON int, e.g. `"c": 601`) now parse as exact `Decimal`; they were rejected, so the momentum strategy saw "market data unavailable" every minute (first paper run, 2026-12-09).

## Unreleased: Risk policy (paper run)
- Looser paper limits, D-054 (owner-approved).

## Unreleased: Phase 5 starter strategy
- P5-1: `tradeplat.strategy.spy_trend`, a pure SPY trend strategy (D-050); `DailyBar` and `Broker.get_daily_bars` (Alpaca bars endpoint, fake broker) (D-051); probe checks daily bars.
- P5-2: `StrategyRunner`; `ops run --strategy spy_trend --ask-to-arm` with plain-language status lines (D-049).
- P5-3: `scripts/paper-trade.sh` starts the database, migrates and runs the worker on the owner's computer.
- P5-4: docs.
- P5-7: `momentum` strategy across all allowlisted symbols (D-053), `IntradayBar` and `Broker.get_intraday_bars`, per-symbol rejection pause, probe prints 5-minute bar stamps; `scripts/paper-trade.sh` runs `momentum` by default (`STRATEGY=spy_trend` for the starter).
- P5-6: `scripts/paper-trade.sh --save-keys` stores the paper keys in the macOS Keychain; runs read them from there (D-052, owner-approved).

## Unreleased: Security
- SECURITY: operator controls are shell-only; no HTTP endpoint without authentication (D-048, owner-approved).

## Unreleased: P3-6
- Verified against the paper account (owner's probe run, all checks passed).
- Read-only paper-account probe, `python -m tradeplat.brokers.alpaca.probe`.

## Milestone 1, Phase 4
- P4-1: audit-backed ledger (Postgres and in-memory), advisory lock, migration 0003 (`event_type` index).
- P4-2: kill switch: default set, audited set with order cancel, operator-only clear after a fresh passing reconciliation.
- P4-3: execution pipeline (`handle_proposal`) and risk state built from the ledger; kill-switch reasons and three submit failures set the switch.
- P4-4: reconciliation (mismatch sets the switch), order updates, equity marks, round trips.
- P4-5: `python -m tradeplat.ops` operator CLI and worker; `AccountSnapshot.previous_close_equity`.
- P4-6: ARCHITECTURE, RUNBOOK, DECISIONS (D-046 to D-048).

## Milestone 1, Phase 3
- P3-1: `Broker` interface and error contract.
- P3-2: in-memory `FakeBroker`.
- P3-3: `AlpacaPaperBroker` (paper URL locked, Decimal parsing, fail-closed mapping), with doc-derived fixtures.
- P3-4: purity contract now also blocks `httpx2`.
- P3-5: docs.

## Unreleased: Risk policy
- Sells that reduce a held position are exempt from the max order notional and the per-symbol daily order limit (D-034, owner-approved).

## Milestone 1, Phase 2
- P2-1: `RiskLimits` / `PAPER_LIMITS` from RISK_POLICY, pinned by tests.
- P2-2: market and account snapshot types in `tradeplat.domain.market`.
- P2-3: pure, fail-closed `tradeplat.risk.assess()` with 30 checks and kill-switch reasons.
- P2-4: purity source-scan test for `tradeplat.risk`.
- P2-5: docs.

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
