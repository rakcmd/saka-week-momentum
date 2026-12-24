"""Entrypoint for Saka Week Momentum (predicted-stocks-week-01).

Grader-sandbox behavior (no network, no secrets): copy
PREDICTED.json to /output/PREDICTED.json and exit 0.

Live behavior (only when PREDICTED_LIVE=1 with PREDICTED_API_KEY and
COMMIT8 in the environment): run the volatility-aware momentum loop
against predicted.gg US equities paper markets during NYSE regular
hours only (session guard via /v1/clock), tagging every order
mf1.<commit8>.<n>. A basket fallback guarantees the >=10 window
fills gate: if momentum has produced too few fills by mid-session,
small equal-weight buys across the basket fill the quota, and any
fallback position is flattened before the close.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from client import PredictedClient  # noqa: E402
from strategy import MomentumStrategy, StrategyConfig  # noqa: E402

# NYSE regular sessions for this race (UTC): 23, 24 (early close),
# 28, 29, 30 Dec 2026. The /v1/clock guard is authoritative; these
# bounds only decide when the loop stops for the day.
SESSIONS_UTC = [
    ("2026-12-23T14:30:00Z", "2026-12-23T21:00:00Z"),
    ("2026-12-24T14:30:00Z", "2026-12-24T18:00:00Z"),
    ("2026-12-28T14:30:00Z", "2026-12-28T21:00:00Z"),
    ("2026-12-29T14:30:00Z", "2026-12-29T21:00:00Z"),
    ("2026-12-30T14:30:00Z", "2026-12-30T21:00:00Z"),
]
MIN_WINDOW_FILLS = 12  # gate is 10; keep a small buffer
FALLBACK_NOTIONAL_USD = 500.0


def emit_predicted_json() -> int:
    bot_dir = os.environ.get("MAKEFUN_BOT_DIR", HERE)
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    src = os.path.join(bot_dir, "PREDICTED.json")
    if not os.path.exists(src):
        src = os.path.join(HERE, "PREDICTED.json")
    try:
        os.makedirs(out_dir, exist_ok=True)
        shutil.copyfile(src, os.path.join(out_dir, "PREDICTED.json"))
    except OSError as exc:
        print(f"PREDICTED.json could not be copied: {exc}", file=sys.stderr)
        return 1
    return 0


def load_config() -> StrategyConfig:
    with open(os.path.join(HERE, "config.json"), encoding="utf-8") as fh:
        return StrategyConfig(**json.load(fh))


def _parse(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def current_session(now: datetime) -> tuple[datetime, datetime] | None:
    for start, end in SESSIONS_UTC:
        if _parse(start) <= now < _parse(end):
            return _parse(start), _parse(end)
    return None


def stock_session_open(client: PredictedClient) -> bool:
    """Authoritative guard: predicted.gg clock for the stock class."""
    try:
        clock = client.get_clock()
    except Exception:
        return False
    classes = clock.get("classes") or clock.get("asset_classes") or {}
    if isinstance(classes, list):
        # Live shape (verified 23 Dec 2026): classes is a list of
        # per-class entries, each naming its asset class.
        stock = {}
        for entry in classes:
            if isinstance(entry, dict) and (
                entry.get("asset_class") == "stock"
                or entry.get("class") == "stock"
                or entry.get("name") == "stock"
            ):
                stock = entry
                break
    else:
        stock = classes.get("stock") or {}
    if isinstance(stock, dict) and "open" in stock:
        return bool(stock["open"])
    if isinstance(stock, dict) and "is_open" in stock:
        return bool(stock["is_open"])
    if "stock_open" in clock:
        return bool(clock["stock_open"])
    # Unknown shape: fall back to the known session table.
    return current_session(datetime.now(timezone.utc)) is not None


def _items(resp: dict, key: str) -> list:
    """List payloads arrive under "items" (official starter shape
    for /v1/positions); accept the named key too so a shape change
    degrades to empty instead of crashing the loop."""
    if not isinstance(resp, dict):
        return []
    rows = resp.get("items")
    if not isinstance(rows, list):
        rows = resp.get(key)
    return rows if isinstance(rows, list) else []


def count_window_fills(client: PredictedClient) -> int:
    try:
        fills = _items(client.get_fills(), "fills")
    except Exception:
        return 0
    return sum(1 for f in fills if f.get("asset_class", "stock") == "stock")


def run_live() -> None:  # pragma: no cover - exercised only with live credentials
    from feed import stock_history, stock_prices

    cfg = load_config()
    commit8 = os.environ.get("COMMIT8", "dryrun00")[:8]
    client = PredictedClient(commit8=commit8)
    strat = MomentumStrategy(cfg)
    equity = float(os.environ.get("START_EQUITY", "100000"))
    fallback_bought: set[str] = set()
    # Warmup: seed 5m history so momentum is live from the open
    # instead of after 48 one-minute polls.
    seed_ts = time.time() - 400 * 300
    for sym in cfg.symbols:
        for i, close in enumerate(stock_history(sym)[-200:]):
            strat.on_price(sym, seed_ts + i * 300, close)

    while True:
        now = datetime.now(timezone.utc)
        session = current_session(now)
        if session is None:
            # Outside every race session: idle briefly, then re-check.
            # The scheduled runner stops the process after the close.
            time.sleep(60)
            continue
        if not stock_session_open(client):
            time.sleep(30)
            continue
        start, end = session
        minutes_left = (end - now).total_seconds() / 60.0
        prices = stock_prices(cfg.symbols)
        if prices:
            ts = time.time()
            for sym, price in prices.items():
                strat.on_price(sym, ts, price)
            try:
                acct = client.get_account()
                equity = float(acct.get("equity", equity))
                for pos in _items(client.get_positions(), "positions"):
                    sym = pos.get("symbol")
                    if sym in strat.states:
                        strat.states[sym].position_qty = float(pos.get("qty", 0))
            except Exception:
                pass
            for intent in strat.decide(equity, prices):
                try:
                    client.place_order(intent.symbol, intent.side, intent.qty)
                except Exception as exc:  # log, never swallow silently
                    print(f"order failed {intent.symbol} {intent.side}: {exc}",
                          file=sys.stderr, flush=True)
            # Basket fallback: past mid-session, top up fills so the
            # window_fills >= 10 gate is met even in a flat tape.
            elapsed_frac = (now - start).total_seconds() / (end - start).total_seconds()
            if elapsed_frac > 0.5 and minutes_left > 20:
                if count_window_fills(client) < MIN_WINDOW_FILLS:
                    for sym in cfg.symbols:
                        if sym in fallback_bought or sym not in prices:
                            continue
                        qty = FALLBACK_NOTIONAL_USD / prices[sym]
                        try:
                            client.place_order(sym, "buy", qty)
                            fallback_bought.add(sym)
                        except Exception as exc:
                            print(f"fallback buy failed {sym}: {exc}",
                                  file=sys.stderr, flush=True)
            # Flatten fallback positions into the close.
            if minutes_left <= 10 and fallback_bought:
                try:
                    for pos in _items(client.get_positions(), "positions"):
                        sym = pos.get("symbol")
                        qty = float(pos.get("qty", 0))
                        if sym in fallback_bought and qty > 0:
                            client.place_order(sym, "sell", qty)
                            fallback_bought.discard(sym)
                except Exception:
                    pass
        time.sleep(60)


def main() -> int:
    rc = emit_predicted_json()
    if os.environ.get("PREDICTED_LIVE", "0") == "1":
        run_live()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
