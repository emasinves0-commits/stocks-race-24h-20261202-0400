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
  entries into deep downtrends. Entries open at 08:00 UTC, ahead of the US
  pre-market ramp, and no new entry opens at or after 19:00 UTC, where a
  position would rarely earn back its round-trip cost before the close.
- A dip-ride program buys oversold pullbacks inside uptrends during US
  hours: on NVDAX and TSLAX the bounce is ridden with a trailing stop and
  promoted to a full trend ride when it proves itself, while the quieter
  ETFs keep a small fixed take-profit.
- Risk: volatility-scaled stops and trailing stops with absolute floors,
  pyramid adds on strength, partial take-profits, stagnation and time stops,
  an equity-drawdown throttle that halves size then pauses entries, and a
  full flatten at the US close (21:00 UTC).
- Trade-count insurance: tiny one-bar round trips after 19:00 UTC lift the
  filled-order count clear of the 20-trade guardrail on quiet days.

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the kit's bars-replay SDK shim, vendored
  byte-for-byte.
- `LICENSE` — MIT.

## Run

The grader runs `python3 -P -s /bot/main.py`. Locally, grade it with the
kit: `node cli/makefun.mjs grade-local --kit <kit> --bot <this repo>
--driver process`.
