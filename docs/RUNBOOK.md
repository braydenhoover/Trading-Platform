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
Commands run on the host, inside the backend environment, with the paper keys and `DATABASE_URL` in the environment (never on the command line). There is no HTTP endpoint for any of these on purpose.

```
uv run python -m tradeplat.ops kill-switch status
uv run python -m tradeplat.ops kill-switch set --reason "why"
uv run python -m tradeplat.ops kill-switch clear --reason "why it is safe"
```

- The switch is **set** when there is no record, and the worker sets it again every time it starts (`actor=worker`, `reason=startup`).
- Setting it cancels all open orders. It never closes positions; flattening is your call (do it in the Alpaca paper dashboard, then reconcile).
- Clearing is refused unless a reconciliation has passed *after* the switch was set and within the last 5 minutes. Run `reconcile` first.
- Other setters: `reconciler` (mismatch), `risk_engine` (daily, weekly, drawdown or losing-streak limit), `execution` (3 consecutive submit failures). `kill-switch status` shows who set it and why.
- Clearing resets the submit-failure and losing-round-trip counters. A drawdown trip needs your review before clearing (RISK_POLICY).

## Worker and proposals
```
uv run python -m tradeplat.ops run            # sets the switch, then reconciles every 60 s
uv run python -m tradeplat.ops reconcile      # one run; exit 0 only if it passed
uv run python -m tradeplat.ops propose --symbol AAPL --side buy --qty 10 --limit 187.25
```
Arming for the day: start the worker, wait for a passing reconciliation (it also records today's equity mark), then `kill-switch clear`. Every proposal goes through the risk engine; failed checks are printed.

## Daily paper run (Phase 5)
One time, save the paper keys in the macOS Keychain (D-052). Each value is asked twice and nothing is shown:

```sh
cd ~/Trading-Platform
git pull
./scripts/paper-trade.sh --save-keys
```

Each market day, open Docker Desktop, then in Terminal:

```sh
cd ~/Trading-Platform
./scripts/paper-trade.sh
```

- Keys set in the environment (`APCA_`/`ALPACA_` names) take precedence over the Keychain. To replace saved keys, run `--save-keys` again. To remove them, delete the two "tradeplat" items in Keychain Access.

- The first run creates random local database passwords in `.env` (git-ignored). Do not delete it: the database was created with those passwords.
- The worker starts with trading off, reconciles, then asks you to type `yes`. Until you do, nothing trades.
- One line per minute: the reconciliation result, then what the strategy did (`no trade`, `proposal SUBMITTED`, `proposal REJECTED by the risk engine (...)`).
- `KILL SWITCH SET by ...` means trading stopped by itself. Read the reason, check the Alpaca paper dashboard, then Control-C and start again to re-arm (see "Reconciliation mismatch" if it was a mismatch).
- Control-C stops the worker. Open day orders expire at the close. The Mac stays awake while it runs (`caffeinate`), but keep the lid open.
- The default strategy is `core_momentum` (D-055): about half the account is bought and held long-term in SPY, QQQ, DIA and IWM (building it takes about a dozen orders, one a minute), and `momentum` trades the other six stocks on 5-minute signals and holds them overnight until its own exit signal (D-056). The core holdings are never sold by the platform; to sell them, use `ops propose`. Spare cash (beyond a 10% cash floor and room for one more trade) is parked in SGOV, a Treasury bill fund, and sold automatically when a trade needs the money (D-057). `STRATEGY=momentum` runs intraday only (all 10 stocks); `STRATEGY=spy_trend` the SPY starter. Rules: ARCHITECTURE "Strategies", DECISIONS D-050, D-053, D-055.
- Momentum reads 5-minute bars from the last few sessions, so it can trade (and exit an overnight position) from 09:45 ET. Positions stay open overnight whether or not the worker runs; stopping the worker or a kill-switch trip never sells them. Each morning's start sets the kill switch, reconciles (the carried positions must match the broker) and asks for `yes` as usual.

## Paper-account probe (P3-6)
Read-only check that the Alpaca adapter understands your paper account. It sends only GET requests and never prints keys, account numbers or ids.

```sh
# in a shell where APCA_API_KEY_ID and APCA_API_SECRET_KEY (or the ALPACA_ names) are exported
cd backend
uv run python -m tradeplat.brokers.alpaca.probe
```
Each line reads PASS, FAIL or INFO; exit code 0 means all passed. `--record DIR` also writes the raw responses with ids redacted, for replacing the doc-derived fixtures.

## Reconciliation mismatch
A mismatch is audited as `reconciliation.mismatch` with the list of issues and sets the switch. Typical causes: an order placed outside the platform (for example in the Alpaca dashboard), a position changed by hand, or a fill the platform did not see.

1. `kill-switch status` and read the issues (`reconcile` prints them too).
2. Compare with the Alpaca paper dashboard. Cancel unknown orders there if needed.
3. When you understand the difference, accept the broker's state as the new baseline: `reconcile --rebaseline` (audited as `operator`).
4. `reconcile` again to confirm a normal pass, then `kill-switch clear --reason "..."`.

A broker outage is not a mismatch: the run reports `unavailable` and the risk engine rejects new orders once the last pass is more than 5 minutes old.

## Incident response
_TBD._
