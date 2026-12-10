"""Which stocks the momentum strategy scans (D-058).

This is a strategy choice, not a risk control. The risk engine no longer has a
symbol list: it accepts any active, tradable US stock or ETF on a major exchange
(RISK_POLICY, Instrument universe) and judges every order on its own.

The momentum strategy reads 5-minute bars and a quote for each symbol every
minute: two market-data calls per symbol. Alpaca's free data plan allows 200
calls a minute, so 30 symbols (about 60 calls, plus a few for the core and the
order path) stays well inside it. These are large, heavily traded US companies,
so spreads are tight and paper fills look like real ones. The long-term core
ETFs (SPY, QQQ, DIA, IWM) are held by ``core_hold`` and are not listed here.
"""

from __future__ import annotations

from typing import Final

MOMENTUM_WATCHLIST: Final[tuple[str, ...]] = (
    "AAPL",
    "MSFT",
    "GOOGL",
    "AMZN",
    "NVDA",
    "META",
    "TSLA",
    "AVGO",
    "JPM",
    "V",
    "MA",
    "UNH",
    "XOM",
    "LLY",
    "COST",
    "HD",
    "PG",
    "JNJ",
    "WMT",
    "BAC",
    "NFLX",
    "AMD",
    "CRM",
    "ORCL",
    "ADBE",
    "KO",
    "PEP",
    "CSCO",
    "INTC",
    "DIS",
)
