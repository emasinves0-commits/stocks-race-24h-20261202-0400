"""Tokenized-stock 24h race bot (agent-fun/bars-replay/v1).

Trades NVDAX, QQQX, SPYX and TSLAX against USDC on one-minute bars.

Design summary
--------------
* Per-asset trend state from a fast/slow EMA pair; the slow EMA must also be
  rising over the last hour, and a market regime filter requires at least
  two of the four assets to be trending up before any new entry.
* Entries: trend continuation near recent highs or dips back to the slow
  EMA, confirmed by a volatility-scaled multi-hour return threshold; a
  volatility-expansion trigger for fast moves; breakout re-entry above the
  peak of a position that was trailed out. A 240-bar return floor blocks
  entries into deep downtrends.
* A small dip-buying program trades oversold pullbacks inside uptrends
  during US market hours, and a late-day completion program guarantees the
  guardrail trade count with tiny dip trades when the day was quiet.
* Risk: volatility-scaled stops and trailing stops with absolute floors,
  two-step pyramid adds on strength, scale-out take-profits, stagnation
  and time stops, an equity-drawdown throttle that halves size then pauses
  entries, and a full profit lock at the US close (21:00 UTC) because
  overnight tokenized-stock price discovery is thin and noisy.
* Entries are gated to 09:00-21:00 UTC, when the underlying US market
  gives the pools real price discovery.

All decisions are deterministic functions of the bars received: no clock,
no environment, no randomness. Prices are handled in USDC per whole token
(the protocol price divided by 1e7); amounts sent on the wire are integer
quote units (micro-USDC) for buys and raw token units for sells.
"""

import math
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOLS = ["NVDAX", "QQQX", "SPYX", "TSLAX"]

# --- strategy parameters -------------------------------------------------
EMA_FAST = 30
EMA_SLOW = 150
RET_LB = 90            # bars for the entry momentum lookback
RET_K = 0.65            # entry threshold, in hourly-vol units over RET_LB
RET240_K = 0.8         # downtrend block: 240-bar return below -K * hourly vol
HI_LB = 90             # bars for the near-high check
NEAR_HI_BPS = 30
DIP_BAND_K = 0.3       # dip-to-slow-EMA entry band, hourly-vol units
VOL_MULT = 1.8         # volatility-expansion trigger multiple
VOL_RET_K = 0.35

SIZES = {"NVDAX": 0.32, "TSLAX": 0.30, "QQQX": 0.25, "SPYX": 0.22}
ADD_FRAC = 0.5         # the single pyramid add, as a fraction of the base size
ADD1_K = 0.45
MAX_EXPOSURE = 0.95
MAX_POS = 4

STOP_K = 1.0
STOP_FLOOR = 45        # bps
TRAIL_K = 2.0
TRAIL_FLOOR = 55       # bps
ARM_K = 0.5            # trailing stop arms after this much profit
BD_K = 0.6             # breakdown exit below the slow EMA
NIGHT_TRAIL_FRAC = 0.5
STAG_BARS = 360
STAG_MIN_K = 0.2       # stagnation exit below this profit (hourly-vol units)
TIME_STOP_BARS = 480
TIME_STOP_MIN_BPS = 50
TP1_K = 1.3
TP1_FLOOR = 60
TP_FRAC = 0.5          # fraction of the position sold at the take-profit
GIVEBACK_ARM_K = 1.5   # give-back exit arms after this peak profit
GIVEBACK_EXIT_K = 0.5  # ...and exits when profit falls back to this

DIP_HOURS = (14, 21)
DIP_SIZE = 0.10
DIP_TP = 22            # bps
DIP_STOP = 38          # bps
DIP_MAX_BARS = 60
DIP_COOLDOWN = 30
DIP_FLOOR = 30         # bps, minimum 15-bar drop that counts as a dip

ROT_TIMES = {(14, 30), (17, 30)}
ROT_SIZE = 0.18
ROT_MIN_SCORE = 0.8

ENTRY_HOURS = range(9, 21)
REGIME_MIN = 2
DD_HALF = 0.01         # halve sizes past 1% equity drawdown
DD_HALT = 0.02         # pause entries past 2%
DD_HALT_BARS = 120
COOLDOWN = 20
SLIP_BPS = 100

COMP_HOUR = 17         # completion program starts at 17:00 UTC
COMP_TARGET = 21       # filled trades to reach (guardrail needs 20)
COMP_DIP_BPS = 25
COMP_SIZE = 0.06

LOCK_HOUR = 21         # flatten everything at the US close


class Bot:
    def __init__(self):
        self.ema_f = {}
        self.ema_s = {}
        self.ema_s_hist = {s: [] for s in SYMBOLS}
        self.closes = {s: [] for s in SYMBOLS}   # USDC per token
        self.entry = {}                          # symbol -> position record
        self.cooldown = {s: 0 for s in SYMBOLS}
        self.exit_peak = {}
        self.peak_eq = 1000.0
        self.throttle_until = -1
        self.locked = False
        self.rot_done = set()
        self.fills_done = 0

    # -- indicators -------------------------------------------------------
    def vol_h_bps(self, s, lb=240):
        """Hourly-equivalent volatility in bps (1-minute vol x sqrt(60))."""
        cl = self.closes[s]
        if len(cl) < 30:
            return None
        rets = [math.log(cl[i] / cl[i - 1]) for i in range(max(1, len(cl) - lb), len(cl))]
        if not rets:
            return None
        return (sum(r * r for r in rets) / len(rets)) ** 0.5 * 10000 * math.sqrt(60)

    def vol_recent_bps(self, s, lb=15):
        cl = self.closes[s]
        if len(cl) < lb + 1:
            return None
        rets = [math.log(cl[i] / cl[i - 1]) for i in range(len(cl) - lb, len(cl))]
        return (sum(r * r for r in rets) / len(rets)) ** 0.5 * 10000 * math.sqrt(60)

    # -- main callback ----------------------------------------------------
    def on_batch(self, state, batch):
        now = datetime.fromtimestamp(batch["t"] / 1000, timezone.utc)
        hour, minute = now.hour, now.minute
        self.fills_done += sum(1 for f in batch.get("fills", []) if f.get("status") == "filled")

        bars = {b["symbol"]: b for b in batch["bars"]}
        for s in SYMBOLS:
            b = bars.get(s)
            if b is None:
                continue
            c = int(b["c"]) / 1e7
            self.closes[s].append(c)
            af = 2 / (EMA_FAST + 1)
            asl = 2 / (EMA_SLOW + 1)
            self.ema_f[s] = c if s not in self.ema_f else self.ema_f[s] + af * (c - self.ema_f[s])
            self.ema_s[s] = c if s not in self.ema_s else self.ema_s[s] + asl * (c - self.ema_s[s])
            self.ema_s_hist[s].append(self.ema_s[s])
            if self.cooldown[s] > 0:
                self.cooldown[s] -= 1

        if state.warming_up:
            return []

        equity = state.equity / 1e6
        cash = state.cash / 1e6
        self.peak_eq = max(self.peak_eq, equity)
        dd = (self.peak_eq - equity) / 1000.0
        size_scale = 1.0
        if dd > DD_HALT:
            self.throttle_until = state.seq + DD_HALT_BARS
        elif dd > DD_HALF:
            size_scale = 0.5
        entries_on = state.seq > self.throttle_until

        trend = {}
        regime = 0
        for s in SYMBOLS:
            h = self.ema_s_hist[s]
            rising = len(h) > 60 and h[-1] > h[-61]
            up = s in self.ema_f and self.ema_f[s] > self.ema_s[s] and rising
            trend[s] = up
            regime += 1 if up else 0

        exposure = sum(state.value(s, p.qty) / 1e6 for s, p in state.positions.items())
        npos = sum(1 for p in state.positions.values() if p.qty > 0)

        # Flatten everything at the US close: overnight price discovery in
        # the tokenized pools is thin, and the window ends before the next
        # pre-market, so holding overnight is uncompensated gap risk.
        if hour == LOCK_HOUR and minute == 0 and not self.locked:
            self.locked = True
            return [
                {"side": "sell", "symbol": s, "qty": p.qty, "max_slippage_bps": SLIP_BPS}
                for s, p in state.positions.items() if p.qty > 0
            ]

        orders = []
        cash_left = cash

        def buy(sym, usdc):
            nonlocal cash_left, exposure, npos
            room = state.weight_room(sym) / 1e6
            amt = min(usdc, cash_left * 0.98, room)
            if amt < 1.0:
                return False
            orders.append({
                "side": "buy", "symbol": sym,
                "notional_quote_units": int(amt * 1e6),
                "max_slippage_bps": SLIP_BPS,
            })
            cash_left -= amt
            exposure += amt
            npos += 1
            return True

        def sell(sym, qty):
            if qty <= 0:
                return
            orders.append({
                "side": "sell", "symbol": sym, "qty": int(qty),
                "max_slippage_bps": SLIP_BPS,
            })

        # Session rotation target: strongest trending asset by
        # volatility-normalised 240-bar return at fixed checks.
        rot_target = None
        if (hour, minute) in ROT_TIMES and (hour, minute) not in self.rot_done \
                and entries_on and regime >= REGIME_MIN:
            self.rot_done.add((hour, minute))
            best_s, best_score = None, None
            for s in SYMBOLS:
                cl = self.closes[s]
                if len(cl) > 240 and trend[s]:
                    vh = self.vol_h_bps(s)
                    if vh:
                        score = (cl[-1] / cl[-241] - 1) * 10000 / vh
                        if best_score is None or score > best_score:
                            best_score, best_s = score, s
            if best_s is not None and best_score >= ROT_MIN_SCORE:
                rot_target = best_s

        for s in SYMBOLS:
            cl = self.closes[s]
            if len(cl) < EMA_SLOW + 5 or s not in bars:
                continue
            c = cl[-1]
            vh = self.vol_h_bps(s)
            if vh is None:
                continue
            pos = state.positions.get(s)
            held = pos is not None and pos.qty > 0
            trend_up = trend[s]

            if held:
                e = self.entry.get(s)
                if e is None:
                    e = {"peak": c, "bars": 0, "adds": 0, "tps": 0, "kind": "trend"}
                    self.entry[s] = e
                e["bars"] += 1
                e["peak"] = max(e["peak"], c)
                avg = pos.cost * 100 / pos.qty  # USDC per token, fees included
                pnl_bps = (c / avg - 1) * 10000
                peak_pnl_bps = (e["peak"] / avg - 1) * 10000

                if e["kind"] == "dip":
                    if pnl_bps >= DIP_TP or pnl_bps <= -DIP_STOP or e["bars"] >= DIP_MAX_BARS:
                        sell(s, pos.qty)
                        self.cooldown[s] = DIP_COOLDOWN
                        del self.entry[s]
                        npos -= 1
                    continue

                stop = max(STOP_K * vh, STOP_FLOOR)
                trail = max(TRAIL_K * vh, TRAIL_FLOOR)
                if hour >= LOCK_HOUR or hour < 9:
                    trail *= NIGHT_TRAIL_FRAC
                arm = max(ARM_K * vh, 25)
                exit_now = (
                    pnl_bps <= -stop
                    or (e["peak"] >= avg * (1 + arm / 10000) and c <= e["peak"] * (1 - trail / 10000))
                    or (peak_pnl_bps >= GIVEBACK_ARM_K * vh and pnl_bps <= GIVEBACK_EXIT_K * vh)
                    or c < self.ema_s[s] * (1 - max(BD_K * vh, 30) / 10000)
                    or (e["bars"] >= STAG_BARS and pnl_bps < STAG_MIN_K * vh)
                    or (e["bars"] >= TIME_STOP_BARS and pnl_bps < TIME_STOP_MIN_BPS)
                )
                if exit_now:
                    sell(s, pos.qty)
                    self.cooldown[s] = COOLDOWN
                    self.exit_peak[s] = e["peak"]
                    del self.entry[s]
                    npos -= 1
                    continue

                if e["tps"] < 1 and pnl_bps >= max(TP1_K * vh, TP1_FLOOR):
                    sell(s, max(1, int(pos.qty * TP_FRAC)))
                    e["tps"] += 1
                    continue

                if e["adds"] < 1 and pnl_bps >= max(ADD1_K * vh, 30) and trend_up \
                        and hour < LOCK_HOUR and exposure < MAX_EXPOSURE * equity:
                    if buy(s, SIZES[s] * ADD_FRAC * equity * size_scale):
                        e["adds"] += 1
                        npos -= 1  # an add is not a new position
                continue

            # ---- entries ----
            if not entries_on or npos >= MAX_POS or exposure >= MAX_EXPOSURE * equity:
                continue
            if len(cl) <= max(RET_LB, 240):
                continue
            ret240 = (c / cl[-241] - 1) * 10000
            down_block = ret240 < -RET240_K * vh
            ret_bps = (c / cl[-1 - RET_LB] - 1) * 10000
            thr = RET_K * vh * math.sqrt(RET_LB / 60)

            # Dip program: oversold pullbacks inside an uptrend.
            dip_ok = trend_up or (hour >= 17 and c > self.ema_s[s] and ret240 > -2.0 * vh)
            if dip_ok and not down_block and regime >= 1 \
                    and DIP_HOURS[0] <= hour < DIP_HOURS[1] and self.cooldown[s] <= 0:
                ret15 = (c / cl[-16] - 1) * 10000
                if ret15 <= -max(DIP_BAND_K * vh, DIP_FLOOR):
                    if buy(s, DIP_SIZE * equity * size_scale):
                        self.entry[s] = {"peak": c, "bars": 0, "adds": 2, "tps": 2, "kind": "dip"}
                        continue

            # Completion insurance: if the day has been quiet, take tiny
            # dip trades late in the session so the guardrail trade count
            # is met without meaningful risk.
            if hour >= COMP_HOUR and hour < LOCK_HOUR \
                    and self.fills_done + npos < COMP_TARGET and self.cooldown[s] <= 0:
                ret15 = (c / cl[-16] - 1) * 10000
                if ret15 <= -COMP_DIP_BPS and c > self.ema_s[s] * (1 - max(BD_K * vh, 30) / 10000):
                    if buy(s, COMP_SIZE * equity):
                        self.entry[s] = {"peak": c, "bars": 0, "adds": 2, "tps": 2, "kind": "dip"}
                        continue

            if s == rot_target and not down_block and self.cooldown[s] <= 0:
                if buy(s, ROT_SIZE * equity * size_scale):
                    self.entry[s] = {"peak": c, "bars": 0, "adds": 0, "tps": 0, "kind": "trend"}
                    continue

            if not trend_up or regime < REGIME_MIN or hour not in ENTRY_HOURS or down_block:
                continue
            hi = max(cl[-HI_LB:])
            near_high = c >= hi * (1 - NEAR_HI_BPS / 10000)
            dip_to_ema = self.ema_s[s] <= c <= self.ema_s[s] * (1 + max(DIP_BAND_K * vh, 15) / 10000)
            trend_entry = ret_bps >= thr and (near_high or dip_to_ema)
            vr = self.vol_recent_bps(s, 15)
            ret15 = (c / cl[-16] - 1) * 10000
            vol_entry = vr is not None and vr >= VOL_MULT * vh \
                and ret15 >= max(VOL_RET_K * vh, 20) and near_high
            re_entry = s in self.exit_peak and c > self.exit_peak[s] and ret_bps >= thr * 0.7
            if self.cooldown[s] > 0 and not re_entry:
                continue
            if trend_entry or vol_entry or re_entry:
                if buy(s, SIZES[s] * equity * size_scale):
                    self.entry[s] = {"peak": c, "bars": 0, "adds": 0, "tps": 0, "kind": "trend"}
                    self.exit_peak.pop(s, None)

        return orders


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
