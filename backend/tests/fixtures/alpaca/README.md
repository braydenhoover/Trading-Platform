# Alpaca fixtures (doc-derived, not recorded)

These responses are built from Alpaca's published OpenAPI specs, not recorded
from a live paper account. No credentials were used to make them.

| File | Source |
|---|---|
| `account.json` | Trading API `GET /v2/account` example; `id` and `account_number` replaced. |
| `order_accepted.json` | Trading API `EquityOrderResponse` example; ids, times, qty, price and `time_in_force` changed to match the tests. |
| `order_filled.json` | `order_accepted.json` with fill fields set. |
| `positions.json` | Built from the `Position` schema's required fields (the spec has no example). |
| `snapshot_aapl.json` | Market Data API `GET /v2/stocks/{symbol}/snapshot` example, unchanged. Prices are JSON numbers. |
| `asset_aapl.json` | Trading API `Assets` schema example (`GET /v2/assets/{symbol_or_asset_id}`); `id` replaced. |
| `calendar.json` | Built from the `legacy_calendar_day` schema. |
| `bars_spy.json` | Market Data API `GET /v2/stocks/{symbol}/bars` example shape (`stock_bars_resp_single`); symbol, dates and prices changed. Daily `t` at midnight New York follows the spec's daily option-bar example (UNVERIFIED for stocks; the probe checks it). |

Spec versions used (fetched 2026-12-09):
- `https://docs.alpaca.markets/us/openapi/trading-api.json` v2.0.1, sha256 `b7e6c0abc5eb2d385a3f9ce23abca4af17211cbcac5bde4743fcf22435ae5b83`
- `https://docs.alpaca.markets/us/openapi/market-data-api.json` v1.1, sha256 `b6178325489848f919f6eec74eee60705d0c8aa5ffa4e3bdc940f63d5b7a149e`

Before Phase 5, replace these with responses recorded from the paper account by a
read-only probe, with ids and account numbers redacted (see docs/TASKS P3-6).
