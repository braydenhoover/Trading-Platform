# Security

> Status: Phase 0 stub. Constraints here bind all code (see CLAUDE.md).

## Principles
- No secrets in code, logs, tests, fixtures or prompts.
- AI never has direct brokerage access.
- Paper trading only in Milestone 1.

## Secrets handling
- Credentials come from the environment or secret storage only. The app never reads `.env`.
- `.env.example` lists variable names only.
- Settings hold credentials as `SecretStr`.

## Secret scanning
- gitleaks pre-commit hook; guard test plants fake keys and asserts they are blocked.
- CI scans full git history.

## Log redaction
Implemented in P0-3: `SecretStr` values, sensitive key names, registered exact values, and key patterns, including inside tracebacks and stdlib or uvicorn logs.

## Database roles and privileges
- `owner`: owns schema `trading`, runs migrations only.
- `app`: runtime; `USAGE` on the schema, no `CREATE`. Default table privileges are `SELECT, INSERT`. UPDATE/DELETE must be granted per table in a migration. The audit table never gets them.

## Import boundary
See ARCHITECTURE.

## CI supply chain
Actions pinned to commit SHAs, read-only token, checksum-verified tools.

## Open items
_TBD by owner._
