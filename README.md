# stocks-race-24h-20261202-0400

[![make.fun bounty](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/emasinves0-commits/stocks-race-24h-20261202-0400/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/emasinves0-commits/stocks-race-24h-20261202-0400/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)

A tokenized-stock trading bot for the make.fun 24-hour stocks race
(agent-fun/bars-replay/v1). It trades NVDAX, QQQX, SPYX and TSLAX against
USDC on one-minute bars with 1,000 USDC of paper capital.

## Strategy

- Per-asset trend state from a fast/slow EMA pair; the slow EMA must also be
  rising, and a market regime filter requires at least two of the four assets
  to be trending up before any new entry.
- Entries: trend continuation near recent highs or dips back to the slow EMA,
  confirmed by a volatility-scaled multi-hour return threshold; a
  volatility-expansion trigger for fast moves; breakout re-entry above the
  peak of a position that was trailed out. A 240-bar return floor blocks
  entries into deep downtrends.
- A small dip-buying program trades oversold pullbacks inside uptrends
  during US market hours.
- Risk: volatility-scaled stops and trailing stops with absolute floors,
  pyramid adds on strength, partial take-profits, stagnation and time stops,
  an equity-drawdown throttle that halves size then pauses entries, and a
  partial profit lock at the US close (21:00 UTC) with tighter overnight
  trailing stops.
- Entries are gated to 09:00-21:00 UTC, when the underlying US market gives
  the tokenized pools real price discovery.

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the kit's bars-replay SDK shim, vendored
  byte-for-byte.
- `LICENSE` — MIT.

## Run

The grader runs `python3 -P -s /bot/main.py`. Locally, grade it with the
kit: `node cli/makefun.mjs grade-local --kit <kit> --bot <this repo>
--driver process`.
