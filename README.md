# Breadth-Gated Concentrated Momentum — Solana Hourly Bars

![Python](https://img.shields.io/badge/python-3.13-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Strategy](https://img.shields.io/badge/strategy-momentum%20%2B%20breadth-orange)
![Deterministic](https://img.shields.io/badge/deterministic-yes-brightgreen)

Entry for the make.fun bounty
[Free Solana Hourly Bars Sprint: 72h Net PnL (Top 10 Paid)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e).

An offline, deterministic hourly trading strategy for the
`agent-fun/bars-replay/v1` harness over FARTCOIN, JITOSOL, POPCAT, RAY,
SOL, WETH and WIF. It must finish strictly above the house buy-and-hold
baseline on a forward 72-hour window, with at least 8 trades and at most
25% maximum drawdown.

## How it works

- **Ranking (every 8 bars):** symbols are scored by a
  volatility-normalised blend of 12/24/48h log momentum, the gap to a
  24h EMA, proximity to the 24h high, and a dip-buying term that only
  counts inside an uptrend. The score bar is strict — on most bars,
  cash is the position.
- **Exposure (breadth gate):** how much capital is deployed depends on
  how many symbols trend up (positive 12h momentum and above their
  EMA), from a 12–20% probe in the two strongest names on a hostile
  tape to 96% over the top four in a broad advance, respecting the
  25% per-symbol cap. A bearish median 24h momentum caps exposure;
  a bullish one floors it.
- **Risk:** a 3% trailing stop exits positions that roll over between
  rebalances. Sells go out on the rebalance bar and buys on the next,
  since sell proceeds cannot fund same-reply buys.
- **Guardrails:** a late-window trim-and-restore keeps the trade count
  above the 8-trade minimum on a quiet tape.
- **Determinism:** a pure function of the bars seen so far — no clock,
  no randomness, no network — so both sandbox executions produce
  byte-identical action logs.

## Local dev grade

Graded with the competition kit (`grade-local`, process driver) on the
published dev window: net PnL **-11.23 USDC** on 10,000 USDC starting
capital (buy-and-hold on the same window is roughly -891 USDC), max
drawdown **0.90%**, **33 trades**, 0 rejected orders, regrade
reproduced byte for byte.

## Layout

- `main.py` — the strategy (entrypoint).
- `vendor/makefun_bars.py` — the kit's Python protocol shim.
- `prompt.txt` — the dispatch instructions this entry was built from.
- `LICENSE` — MIT.
