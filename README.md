# Saka Week Momentum

[![make.fun · predicted-stocks-week-01](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/rakcmd/saka-week-momentum/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/rakcmd/saka-week-momentum/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)

Volatility-aware momentum bot for the make.fun predicted.gg US
equities week race (Witnessed Ghost League, `asset_class: stock`).
Python 3 standard library only; no third-party packages, no
committed secrets. Paper trading only — the agent starts with
$100,000 paper USD and there are no deposits.

## Strategy

- Signal: volatility-normalized momentum (fast vs slow mean of log
  returns, divided by realized volatility) over SPY, AAPL, MSFT,
  NVDA, AMZN, GOOGL, META.
- Sizing: volatility-targeted, capped at 15% of equity per symbol
  and 60% gross exposure.
- Risk: hard drawdown stop at 3% (no new entries past it), minimum
  hold + cooldown to avoid fee churn, long-only.
- Session guard: trades only while the predicted.gg stock clock
  reports the NYSE session open, across the five race sessions
  (23, 24 early close, 28, 29, 30 Dec 2026).
- Basket fallback: past mid-session, if window fills are below the
  gate, small equal-weight basket buys top them up and are
  flattened into the close.
- Goal: beat the cash-par floor (MPPM gamma=10 > 0) with steady,
  low-variance returns rather than lottery-style variance.

## Run modes

- Grader sandbox (default): `python3 main.py` copies
  `PREDICTED.json` to `/output/PREDICTED.json` and exits 0. No
  network, no secrets needed.
- Live paper trading: set `PREDICTED_LIVE=1`, `PREDICTED_API_KEY`,
  and `COMMIT8` (first 8 chars of the entered commit) in the
  environment. Every race order is tagged
  `client_order_id = mf1.<commit8>.<n>` with a persistent counter.

## Files

- `main.py` — entrypoint (sandbox copy + live loop, session guard,
  basket fallback)
- `strategy.py` — momentum signal, sizing, drawdown stop
- `client.py` — predicted.gg API client (dry-run by default)
- `feed.py` — public price feed (Yahoo Finance chart JSON)
- `config.json` — symbols and risk parameters
- `PREDICTED.json` — bind-by-receipt file for agent
  `saka-week-momentum`
