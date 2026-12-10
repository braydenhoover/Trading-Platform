# Risk Policy

> Status: **Approved by the owner 2026-12-09.** Conservative starting values for Milestone 1 paper trading, drafted by Claude at the owner's request. **Loosened for the paper run (D-054), approved by the owner 2026-12-09.** **Symbol allowlist replaced by a major-exchange rule (D-058), approved by the owner 2026-12-10.** They bind the risk engine (Phase 2). Until the engine implements a check, it must reject (fail closed).

Every value below is a **recommended default (RD)** with the reason for it. Loosening any of them is an owner decision (see Change control).

## Principles (from CLAUDE.md)
- The risk engine is pure (no I/O) and fails closed: missing or stale input means reject.
- Limit orders only. Regular market hours only.
- Paper trading only in Milestone 1.
- Any reconciliation mismatch sets the kill switch.

## How limits combine
- Every check must pass. One failure rejects the order.
- Where a limit has a percentage and a dollar cap, the **smaller** applies.
- "Equity" means the broker-reported account equity from the latest account snapshot (see Data freshness). "Reference price" means the midpoint of the latest quote for the symbol.

## Instrument universe
| Rule | Value | Reason |
|---|---|---|
| Exchanges | Any US stock or ETF listed on a major exchange: NYSE, Nasdaq, NYSE Arca, NYSE American, Cboe BZX (Alpaca `exchange` codes `NYSE`, `NASDAQ`, `ARCA`, `NYSEARCA`, `AMEX`, `BATS`). No symbol list (was a 10-symbol allowlist until D-058). | Major-exchange listing standards keep out shell companies and OTC names with thin, unreliable quotes. Anything else (OTC, TXSE, crypto, options, indexes) is rejected. |
| Asset metadata | Read from the broker for every order (`GET /v2/assets/{symbol}`): class must be `us_equity`, status `active`, `tradable` true. Missing or older than 60 seconds means reject. | The broker is the source of truth for what a symbol is. |
| Asset classes | US-listed common stocks and plain ETFs only | Options, crypto, OTC and futures add risk the engine does not model yet. |
| Excluded | Leveraged and inverse ETFs, volatility (VIX) products, ETNs, warrants, rights, units, preferreds, notes and debentures. Enforced by rejecting asset names that match these words (for example "2X", "3X", "Ultra", "Bull", "Bear", "Inverse", "Short" (but not "Short-Term"), "VIX", "Warrant", "Preferred"). | Daily-reset products decay and can move 2–3x the index; the others are not plain shares. The name match is a best-effort filter: it may also block a few ordinary companies with such words in their names, which is the safe direction. |
| Minimum price | $5.00 reference price | Avoids penny-stock spreads and halts. |
| Direction | Long only. A sell may not exceed the current position. | No shorting: unbounded loss, borrow rules. |
| Quantity | Whole shares only | Fractional-share rules for limit orders are not yet verified with Alpaca; avoid them until they are. |

## Position and exposure limits
| Rule | Value | Reason |
|---|---|---|
| Max position per symbol | 20% of equity or $20,000 (was 10% / $10,000) | One bad name still cannot sink the account. |
| Cash sweep position (`SGOV` only) | 35% of equity or $35,000 (owner-approved 2026-12-10, D-057) | SGOV holds 0-3 month US Treasury bills and barely moves; it parks cash that is not in stocks. The order cap, gross cap and every other check still apply. |
| Max gross exposure | 90% of equity (was 50%) | At least 10% stays in cash. Still no margin. |
| Max open positions | 10 (was 8) | Caps how many stocks are held at once now that there is no symbol list. |
| Margin | None. Buys must be covered by settled cash, not margin buying power. | Leverage multiplies losses; not needed to test the pipeline. |

## Order limits
| Rule | Value | Reason |
|---|---|---|
| Order type / TIF | Limit, `day` only | From CLAUDE.md (D-004). |
| Max order notional | Buys: 5% of equity or $5,000 (was 2% / $2,000). Sells: exempt (see Sells that reduce a position). | Bigger steps for the paper run; a bug still costs at most one order's worth. |
| Max shares per order | 1,000 (was 500) | Backstop if a price input is wrong; sized for $5,000 orders. |
| Price collar | Buy limit ≤ reference × 1.01; sell limit ≥ reference × 0.99 | Stops fat-finger prices that would fill far from the market. |
| Minimum price sanity | Limit within ±10% of the previous close | Second backstop against a bad reference price. |
| Trading window | 09:35–15:55 America/New_York on regular session days; no orders on early-close days after 12:55 | Skips the volatile open and close auctions. |
| Max orders per day | 60 (all symbols; was 20) | Room for an active intraday strategy; still caps a runaway loop. |
| Max orders per symbol per day | Buys: 8 (was 4). Sells: exempt (see Sells that reduce a position). | Stops churn in one name. |
| Max open (unfilled) orders | 10 (was 5) | Bounds exposure that is not yet visible in positions. |
| Duplicate guard | Reject same symbol and side within 60 seconds of a prior order | Catches double submissions and retries that are not idempotent. |
| Opposite-side guard | Reject an order if an open order on the other side of the same symbol exists | Avoids self-crossing. |

### Sells that reduce a position
A sell may only reduce a long position already held: its quantity may not exceed the shares held minus shares in open sell orders (Direction rule). Such sells are exempt from the max order notional and the per-symbol daily order limit, so a full exit is one order and is never held over to the next day. Every other rule still applies to sells, including the kill switch, trading window, data freshness, instrument universe (exchange rule), whole shares, max shares per order, price collar, previous-close band, max orders per day, max open orders, duplicate guard and opposite-side guard. Buys keep every limit. Approved by the owner 2026-12-09 (D-034).

For a buy, the per-symbol daily count still includes that symbol's sells earlier in the day. The kill switch still blocks every new order, sells included; flattening while it is set is an operator action outside the engine.

## Loss limits
All measured on broker-reported equity, realized plus unrealized.

| Rule | Value | Action | Reason |
|---|---|---|---|
| Daily loss | 4% below start-of-day equity (was 2%) | Set kill switch | Stops a bad day. |
| Weekly loss | 8% below start-of-week equity (was 5%) | Set kill switch | Catches a slow bleed. |
| Drawdown from peak | 15% below the highest end-of-day equity (was 10%) | Set kill switch; owner review required before clearing | Signals that a strategy is broken, not unlucky. |
| Consecutive losing round trips | 8 (was 5) | Set kill switch | Pattern-level circuit breaker; an intraday strategy takes more small losses in a row. |

## Data freshness
Any input older than its limit means reject (fail closed).

| Input | Max age | Reason |
|---|---|---|
| Quote for the symbol | 5 seconds | Prices move; collars need a current reference. |
| Asset metadata for the symbol | 60 seconds | The exchange rule needs current broker data on what the symbol is. |
| Account snapshot (equity, cash) | 60 seconds | Sizing and loss limits depend on it. |
| Positions snapshot | 60 seconds | Exposure and long-only checks depend on it. |
| Last passing reconciliation | 5 minutes | No trading on unverified state (broker is source of truth). |
| Market calendar / clock | Fetched today | Trading window checks need today's session times. |

## Kill switch
| Rule | Value | Reason |
|---|---|---|
| Set by | Reconciliation mismatch; any loss limit; 3 consecutive broker submit failures; operator | Fail closed on anything unexpected. |
| Effect | Reject every new order. Open orders are cancelled. Positions are left as they are. | Automatic liquidation is itself risky; flattening is a human decision. |
| Clear | Operator only, manually, after a reconciliation passes. Never automatic. | A human looks before trading resumes. |
| Audit | Set and clear both write audit events with actor and reason. | Every state change is traceable. |
| Default at startup | Set | The system starts safe and an operator arms it. |

## Change control
- Limits live in a versioned config file in the repo, reviewed by PR. They are not editable at runtime or through the API.
- Loosening any limit needs the owner's explicit approval on the PR. Tightening may be done by any reviewed PR.
- Every PR that changes a limit updates this document and DECISIONS.
- Values here are for paper trading. Before any live trading (post-M1, after employer approval), the owner sets live limits separately; these do not carry over automatically.
