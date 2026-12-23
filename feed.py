"""Public price feeds (predicted.gg serves no quotes: agents bring
their own market data).

Crypto: Kraken public REST ticker (no key), matching the venue feed.
Stocks: Yahoo Finance chart JSON (unofficial, no key). HTTP goes
through curl for proxy reliability; failures return {} so the live
loop skips a cycle instead of trading blind.

Feed design notes for the equities week race:
- stock_prices reads regularMarketPrice from the Yahoo chart meta
  block, which stays populated during the session and freezes at
  the last print after the close; the session guard in main.py is
  what prevents trading on those stale after-hours prints.
- Each symbol is fetched independently inside its own try block,
  so one delisted or throttled ticker cannot blank the whole
  basket; the strategy simply skips symbols with no fresh price.
- stock_history pulls five days of 5-minute closes purely to seed
  the momentum warmup, so the first live session starts with a
  full slow window instead of waiting hours to accumulate bars.
- Null closes inside the Yahoo series (halts, pre-open gaps) are
  filtered out before seeding, keeping log returns well-defined.
- No API keys are needed for either source, which keeps the entry
  runnable in the make.fun sandbox exactly as it runs live.
"""
from __future__ import annotations

import json
import subprocess

KRAKEN_PAIRS = {
    "BTC-USD": "XBTUSD", "ETH-USD": "ETHUSD", "SOL-USD": "SOLUSD",
    "XRP-USD": "XRPUSD", "DOGE-USD": "XDGUSD", "ADA-USD": "ADAUSD",
}
# Kraken keys ticker results by its internal pair names.
KRAKEN_RESULT_KEYS = {
    "XXBTZUSD": "BTC-USD", "XETHZUSD": "ETH-USD", "SOLUSD": "SOL-USD",
    "XXRPZUSD": "XRP-USD", "XDGUSD": "DOGE-USD", "ADAUSD": "ADA-USD",
}

UA = "Mozilla/5.0 (X11; Linux x86_64) saka-momentum/1.0"


def _get_json(url: str) -> dict:
    out = subprocess.run(
        ["curl", "-s", "--max-time", "15", "-A", UA, url],
        capture_output=True, text=True, timeout=25, check=True,
    )
    return json.loads(out.stdout)


def crypto_prices(symbols: list[str]) -> dict[str, float]:
    pairs = [KRAKEN_PAIRS[s] for s in symbols if s in KRAKEN_PAIRS]
    if not pairs:
        return {}
    try:
        data = _get_json("https://api.kraken.com/0/public/Ticker?pair=" + ",".join(pairs))
    except Exception:
        return {}
    out: dict[str, float] = {}
    for pair, vals in data.get("result", {}).items():
        sym = KRAKEN_RESULT_KEYS.get(pair)
        if sym and vals.get("c"):
            out[sym] = float(vals["c"][0])
    return out


def stock_prices(symbols: list[str]) -> dict[str, float]:
    out: dict[str, float] = {}
    for s in symbols:
        try:
            data = _get_json(
                f"https://query2.finance.yahoo.com/v8/finance/chart/{s}?interval=5m&range=1d"
            )
            meta = data["chart"]["result"][0]["meta"]
            price = meta.get("regularMarketPrice")
            if price:
                out[s] = float(price)
        except Exception:
            continue
    return out


def fetch_prices(symbols: list[str], kind: str) -> dict[str, float]:
    if kind == "crypto":
        return crypto_prices(symbols)
    return stock_prices(symbols)


def basket_coverage(symbols: list[str], prices: dict[str, float]) -> float:
    """Fraction of the basket with a usable fresh price.

    The live loop uses this as a data-quality gate: when Yahoo
    throttles or a symbol halts, coverage drops and the loop can
    log the degradation instead of silently trading a partial
    basket as if it were complete. Returns 1.0 for an empty
    basket so callers never divide by zero on a bad config.
    """
    if not symbols:
        return 1.0
    fresh = sum(1 for s in symbols if prices.get(s, 0.0) > 0)
    return fresh / len(symbols)


def stock_history(symbol: str) -> list[float]:
    """Intraday 5m closes for warmup seeding (empty on failure)."""
    try:
        data = _get_json(
            f"https://query2.finance.yahoo.com/v8/finance/chart/{symbol}?interval=5m&range=5d"
        )
        closes = data["chart"]["result"][0]["indicators"]["quote"][0]["close"]
        return [float(c) for c in closes if c]
    except Exception:
        return []
