# Roadmap

## Milestone 1: Alpaca paper trading with risk engine
In scope: proposal → risk engine → Alpaca paper adapter → audit trail, plus reconciliation and a kill switch.

| Phase | Scope | Status |
|---|---|---|
| 0 | Skeleton and guardrails | Done |
| 1 | Domain model and audit store | Done |
| 2 | Risk engine | Done |
| 3 | Broker adapter interface, fake broker, Alpaca paper adapter | Done (verified against the paper account 2026-12-09) |
| 4 | Execution pipeline, reconciliation, kill switch | Done |
| 5 | End-to-end paper run (at least 5 market days) | In progress: starter strategy and run script ready; owner runs it on market days |

Phase 0 exit: `docker compose up` gives a ready API, CI is green, and the four guard tests pass (mode lock, redaction, role privileges, import boundary).

## Out of scope for M1
- AI providers (M2)
- Next.js frontend (M2)
- Redis (only if a concrete need appears)
- Schwab and IBKR adapters (after M1)
- Any live-trading code path. Live trading is also blocked until the owner confirms personal-trading approval with their employer.

## Milestone 2
AI proposal providers and the Next.js frontend. _Details TBD._
