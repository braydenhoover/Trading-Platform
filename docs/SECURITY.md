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
- On the owner's Mac, the Alpaca **paper** keys may be stored in the macOS login Keychain (service `tradeplat-alpaca-paper`, accounts `key_id` and `secret_key`), saved once with `scripts/paper-trade.sh --save-keys`. `security` prompts for each value, so a key never appears on a command line, in shell history, in a file or in the repo. At start the script reads them from the Keychain into the worker's environment only; environment variables, if set, take precedence. Approved by the owner 2026-12-09 (D-052). Paper keys only: live keys are out of scope for M1.

## Secret scanning
- gitleaks pre-commit hook; guard test plants fake keys and asserts they are blocked.
- CI scans full git history.

## Log redaction
Implemented in P0-3: `SecretStr` values, sensitive key names, registered exact values, and key patterns, including inside tracebacks and stdlib or uvicorn logs.

## Database roles and privileges
- `owner`: owns schema `trading`, runs migrations only.
- `app`: runtime; `USAGE` on the schema, no `CREATE`. Default table privileges are `SELECT, INSERT`. UPDATE/DELETE must be granted per table in a migration. The audit table never gets them.

## Audit table (`trading.audit_event`)
- `app`: `SELECT`, and `INSERT` on caller-supplied columns only. It cannot set `id` or `recorded_at`, and has no UPDATE, DELETE, TRUNCATE or DDL.
- Triggers reject UPDATE, DELETE and TRUNCATE for every role, including `owner` and the superuser. Removing that protection takes an explicit migration that drops the trigger, which code review must catch.
- Payloads are domain models dumped to JSON. They must never hold credentials; settings objects are not domain models and are never audited.

## Operator controls
Arming and disarming the kill switch, reconciling, re-baselining and proposing orders are shell commands only (`python -m tradeplat.ops`), run on the host by the owner and audited as `operator`. The HTTP API exposes none of them, because it has no authentication in M1. Adding any such endpoint needs authentication first and the owner's approval (D-048, approved by the owner 2026-12-09).

## Import boundary
See ARCHITECTURE.

## CI supply chain
Actions pinned to commit SHAs, read-only token, checksum-verified tools.

## Open items
_TBD by owner._
