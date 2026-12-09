# Risk Policy

> Status: **Approved by the owner 2026-12-09.** Conservative starting values for Milestone 1 paper trading, drafted by Claude at the owner's request. They bind the risk engine (Phase 2). Until the engine implements a check, it must reject (fail closed).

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
| Allowlist | Explicit list of symbols in config. Starting list: `SPY`, `QQQ`, `IWM`, `DIA`, `AAPL`, `MSFT`, `GOOGL`, `AMZN`, `NVDA`, `META` | Highly liquid, tight spreads, so paper fills look like real fills. Anything not listed is rejected. |
| Asset classes | US-listed common stocks and plain ETFs only | Options, crypto, OTC and futures add risk the engine does not model yet. |
| Excluded | Leveraged and inverse ETFs | Daily-reset products decay and can move 2–3x the index. |
| Minimum price | $5.00 reference price | Avoids penny-stock spreads and halts. |
| Direction | Long only. A sell may not exceed the current position. | No shorting: unbounded loss, borrow rules. |
| Quantity | Whole shares only | Fractional-share rules for limit orders are not yet verified with Alpaca; avoid them until they are. |

## Position and exposure limits
| Rule | Value | Reason |
|---|---|---|
| Max position per symbol | 10% of equity or $10,000 | One bad name cannot sink the account. |
| Max gross exposure | 50% of equity | Half the account stays in cash during M1. |
| Max open positions | 8 | Keeps reconciliation and review manageable. |
| Margin | None. Buys must be covered by settled cash, not margin buying power. | Leverage multiplies losses; not needed to test the pipeline. |

## Order limits
| Rule | Value | Reason |
|---|---|---|
| Order type / TIF | Limit, `day` only | From CLAUDE.md (D-004). |
| Max order notional | Buys: 2% of equity or $2,000. Sells: exempt (see Sells that reduce a position). | Small steps; a bug costs little. |
| Max shares per order | 500 | Backstop if a price input is wrong. |
| Price collar | Buy limit ≤ reference × 1.01; sell limit ≥ reference × 0.99 | Stops fat-finger prices that would fill far from the market. |
| Minimum price sanity | Limit within ±10% of the previous close | Second backstop against a bad reference price. |
| Trading window | 09:35–15:55 America/New_York on regular session days; no orders on early-close days after 12:55 | Skips the volatile open and close auctions. |
| Max orders per day | 20 (all symbols) | Caps a runaway loop. |
| Max orders per symbol per day | Buys: 4. Sells: exempt (see Sells that reduce a position). | Stops churn in one name. |
| Max open (unfilled) orders | 5 | Bounds exposure that is not yet visible in positions. |
| Duplicate guard | Reject same symbol and side within 60 seconds of a prior order | Catches double submissions and retries that are not idempotent. |
| Opposite-side guard | Reject an order if an open order on the other side of the same symbol exists | Avoids self-crossing. |

### Sells that reduce a position
A sell may only reduce a long position already held: its quantity may not exceed the shares held minus shares in open sell orders (Direction rule). Such sells are exempt from the max order notional and the per-symbol daily order limit, so a full exit is one order and is never held over to the next day. Every other rule still applies to sells, including the kill switch, trading window, data freshness, allowlist, whole shares, max shares per order, price collar, previous-close band, max orders per day, max open orders, duplicate guard and opposite-side guard. Buys keep every limit. Approved by the owner 2026-12-09 (D-034).

For a buy, the per-symbol daily count still includes that symbol's sells earlier in the day. The kill switch still blocks every new order, sells included; flattening while it is set is an operator action outside the engine.

## Loss limits
All measured on broker-reported equity, realized plus unrealized.

| Rule | Value | Action | Reason |
|---|---|---|---|
| Daily loss | 2% below start-of-day equity | Set kill switch | Stops a bad day early. |
| Weekly loss | 5% below start-of-week equity | Set kill switch | Catches a slow bleed. |
| Drawdown from peak | 10% below the highest end-of-day equity | Set kill switch; owner review required before clearing | Signals that a strategy is broken, not unlucky. |
| Consecutive losing round trips | 5 | Set kill switch | Pattern-level circuit breaker. |

## Data freshness
Any input older than its limit means reject (fail closed).

| Input | Max age | Reason |
|---|---|---|
| Quote for the symbol | 5 seconds | Prices move; collars need a current reference. |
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
