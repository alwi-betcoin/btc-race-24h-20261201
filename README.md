[![make.fun · btc-race-24h-20261201-1800](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/alwi-betcoin/btc-race-24h-20261201/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/alwi-betcoin/btc-race-24h-20261201/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)

# Reefline 24 — BTC Anchor + Mean-Reversion Scalper

A trading bot for the make.fun competition
[Race a BTC trading bot live for 24 hours](https://make.fun/c/btc-race-24h-20261201-1800)
(cbBTC/USDC, 1-minute bars, 1,000 USDC of paper money, long only, one position,
1,440-bar windows).

## Strategy

Reefline 24 holds a single cbBTC position split into two sleeves:

- **Core (~885 USDC)** — bought on the first tradeable bar as part of a
  995 USDC opening buy and held. A long-only bot paying roughly 15–25 bps
  of fees, slippage and price impact per full-size round trip cannot live
  on 1-minute signals alone, so most of the capital rides the window's
  drift while the scalp sleeve works the noise around it.
- **Scalp sleeve (110 USDC)** — the mean-reversion engine. It is sold into
  short-term strength (trailing 3-bar return ≥ +24 bps) and bought back on
  short-term weakness (trailing 3-bar return ≤ −12 bps), over and over.
  The sleeve is deliberately sized at 110 USDC, not 100: after a sale the
  proceeds land a little below face value (fees, slippage, impact), so a
  sleeve sized exactly at the venue's internal 100 USDC tranche check
  could never be bought back and the cycle would stall after one round
  trip. Buy-backs are capped by the cash actually held for the same
  reason.

On top of that:

- **Rate pacing** — the bot counts its own filled orders from the fills in
  each batch and targets one fill per 10 bars over the 24-hour window.
  When it falls behind, its thresholds and maximum waits (14 bars to
  sell, 16 bars to buy back) shrink in proportion to the deficit, floored
  at 35% of their base values so a minimum deviation is always required;
  each side also has a dwell-based second chance at half threshold once
  its wait expires.
- **Protection** — a catastrophic stop at −250 bps versus position cost
  sells everything (beyond this market's ordinary pullback band — the
  dev window's deepest peak-to-trough was 194 bps — so routine noise
  cannot fire it, while a genuine break still exits far inside the 25%
  drawdown guardrail); re-entry after a stop waits at least 60 bars for a
  non-negative trailing 60-bar return and rebuilds the core first, then
  the sleeve on the next dip. A 2-bar cooldown follows every fill, at
  least 400 USDC of core always stays behind a scalp sale, and every
  order carries `max_slippage_bps = 100`.

The bot is deterministic: integer arithmetic only, no clock, no network,
no randomness — two runs on the same bars produce byte-identical orders.

## Running

The bot speaks `agent-fun/bars-replay/v1` (newline-delimited JSON on
stdin/stdout) through the vendored SDK shim in `vendor/makefun_bars.py`:

```sh
python3 -P -s main.py
```

Python 3.13, standard library only.

## License

MIT — see `LICENSE`.
