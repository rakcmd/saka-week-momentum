"""Volatility-aware momentum strategy tuned for MPPM(gamma=10).

Goal: beat the cash-par floor (MPPM > 0), not maximize variance.
MPPM with gamma=10 heavily penalizes variance, so the strategy keeps
exposure low, sizes positions by realized volatility, diversifies
across symbols, and stops trading after a hard drawdown.

Design notes for the one-week US equities race (five NYSE sessions):
- The ranking splits equity into five daily returns and annualizes
  with 252 trading days, so one bad day hurts far more than one good
  day helps under gamma=10; protecting the downside is the edge.
- Entries require a trend t-statistic above the entry threshold, so
  the bot only joins moves that are statistically distinguishable
  from noise over the slow window instead of chasing single bars.
- Position size scales inversely with realized volatility: quiet
  symbols get more notional, jumpy symbols get less, which keeps
  each position's contribution to portfolio variance roughly even.
- A per-symbol cap and a gross exposure cap bound concentration, so
  no single earnings-style gap can dominate the week's result.
- Exits wait for momentum to fade or flip after a minimum hold,
  avoiding fee churn from brief dips inside an intact trend.
- After any exit a cooldown pauses re-entry in that symbol, which
  stops the bot from immediately re-buying a fading move.
- The hard drawdown stop halts new entries for the rest of the
  race once equity falls 3% from its peak; existing positions can
  still exit, so the book winds down instead of doubling down.
- The strategy is long-only for this race: shorting into a holiday
  week adds borrow-style gap risk the MPPM penalty does not reward.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass
class Bar:
    ts: float
    close: float


@dataclass
class SymbolState:
    symbol: str
    bars: list[Bar] = field(default_factory=list)
    position_qty: float = 0.0
    avg_entry: float = 0.0
    bars_in_position: int = 0
    cooldown_bars: int = 0

    def add(self, ts: float, close: float, keep: int = 400) -> None:
        self.bars.append(Bar(ts, close))
        if len(self.bars) > keep:
            self.bars = self.bars[-keep:]

    def returns(self) -> list[float]:
        out = []
        for a, b in zip(self.bars, self.bars[1:]):
            if a.close > 0:
                out.append(math.log(b.close / a.close))
        return out

    def realized_vol(self, window: int = 60) -> float:
        r = self.returns()[-window:]
        if len(r) < 5:
            return 0.0
        mean = sum(r) / len(r)
        var = sum((x - mean) ** 2 for x in r) / len(r)
        return math.sqrt(var)

    def momentum(self, fast: int = 12, slow: int = 48) -> float:
        """Trend t-statistic over the slow window.

        Mean log return divided by its standard error: a steady
        drift scores high, noise around zero scores near zero, and
        a fading trend decays as old bars leave the window. (The
        earlier fast-minus-slow form scored ~0 in any constant
        trend, so it never entered.)
        """
        r = self.returns()
        if len(r) < slow:
            return 0.0
        window = r[-slow:]
        mean = sum(window) / slow
        vol = self.realized_vol()
        if vol <= 0:
            return 0.0
        return mean / (vol / math.sqrt(slow)) / 4.0


@dataclass
class StrategyConfig:
    symbols: list[str]
    max_position_pct: float = 0.10      # per-symbol cap, fraction of equity
    max_gross_pct: float = 0.60         # total gross exposure cap
    entry_threshold: float = 0.60       # |momentum| needed to open (fee-aware)
    exit_threshold: float = 0.15        # |momentum| below which we flatten
    vol_target: float = 0.004           # per-bar vol target for sizing
    max_drawdown_stop: float = 0.03     # hard stop: halt new entries past 3% DD
    min_trade_usd: float = 25.0
    min_hold_bars: int = 8              # avoid fee churn on brief momentum dips
    cooldown_bars: int = 12             # pause re-entry after an exit
    allow_short: bool = False


@dataclass
class OrderIntent:
    symbol: str
    side: str  # "buy" | "sell"
    qty: float
    reason: str


class MomentumStrategy:
    def __init__(self, cfg: StrategyConfig):
        self.cfg = cfg
        self.states = {s: SymbolState(s) for s in cfg.symbols}
        self.peak_equity = 0.0
        self.halted = False

    def on_price(self, symbol: str, ts: float, price: float) -> None:
        if symbol in self.states:
            self.states[symbol].add(ts, price)

    def drawdown(self, equity: float) -> float:
        self.peak_equity = max(self.peak_equity, equity)
        if self.peak_equity <= 0:
            return 0.0
        return max(0.0, (self.peak_equity - equity) / self.peak_equity)

    def decide(self, equity: float, prices: dict[str, float]) -> list[OrderIntent]:
        cfg = self.cfg
        if equity <= 0:
            return []
        dd = self.drawdown(equity)
        if dd >= cfg.max_drawdown_stop:
            self.halted = True
        intents: list[OrderIntent] = []
        gross = sum(
            abs(st.position_qty * prices.get(sym, 0.0))
            for sym, st in self.states.items()
        )
        for sym, st in self.states.items():
            price = prices.get(sym, 0.0)
            if price <= 0:
                continue
            mom = st.momentum()
            if st.position_qty != 0.0:
                st.bars_in_position += 1
                # Exit when momentum fades or flips, after a minimum hold
                # so brief dips do not churn fees.
                flipped = (st.position_qty > 0 and mom < 0) or (
                    st.position_qty < 0 and mom > 0
                )
                if st.bars_in_position >= cfg.min_hold_bars and (
                    abs(mom) < cfg.exit_threshold or flipped
                ):
                    intents.append(
                        OrderIntent(sym, "sell" if st.position_qty > 0 else "buy",
                                    abs(st.position_qty), f"exit mom={mom:.3f}")
                    )
                continue
            if st.cooldown_bars > 0:
                st.cooldown_bars -= 1
                continue
            if self.halted:
                continue
            if mom > cfg.entry_threshold or (cfg.allow_short and mom < -cfg.entry_threshold):
                vol = st.realized_vol()
                if vol <= 0:
                    continue
                # Volatility-targeted sizing, capped per symbol and by gross room.
                size_pct = min(cfg.max_position_pct, cfg.vol_target / vol * 0.05)
                room = max(0.0, cfg.max_gross_pct * equity - gross)
                notional = min(size_pct * equity, room)
                if notional < cfg.min_trade_usd:
                    continue
                qty = notional / price
                side = "buy" if mom > 0 else "sell"
                intents.append(OrderIntent(sym, side, qty, f"entry mom={mom:.3f} vol={vol:.5f}"))
                gross += notional
        return intents

    def exposure_report(self, equity: float, prices: dict[str, float]) -> dict:
        """Snapshot of live exposure for the session log.

        Reports gross notional, the largest single-symbol share of
        equity, how many symbols currently hold a position, and
        whether the drawdown halt has tripped. The runner prints
        this once per cycle so a human reviewing the session can
        see concentration building before it becomes a problem,
        without the strategy itself acting on the report.
        """
        notionals = {
            sym: abs(st.position_qty * prices.get(sym, 0.0))
            for sym, st in self.states.items()
            if st.position_qty != 0.0
        }
        gross = sum(notionals.values())
        largest = max(notionals.values(), default=0.0)
        return {
            "gross_usd": round(gross, 2),
            "gross_pct": round(gross / equity, 4) if equity > 0 else 0.0,
            "largest_pct": round(largest / equity, 4) if equity > 0 else 0.0,
            "open_symbols": len(notionals),
            "halted": self.halted,
            "drawdown": round(self.drawdown(equity), 4),
        }

    def apply_fill(self, symbol: str, side: str, qty: float, price: float) -> None:
        st = self.states[symbol]
        signed = qty if side == "buy" else -qty
        was_flat = st.position_qty == 0.0
        new_qty = st.position_qty + signed
        if new_qty == 0:
            st.avg_entry = 0.0
            st.bars_in_position = 0
            st.cooldown_bars = self.cfg.cooldown_bars
        elif was_flat or (st.position_qty > 0) == (signed > 0):
            total = abs(st.position_qty) + qty
            st.avg_entry = (st.avg_entry * abs(st.position_qty) + price * qty) / total
            if was_flat:
                st.bars_in_position = 0
        st.position_qty = new_qty
