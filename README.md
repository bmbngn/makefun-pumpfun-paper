# Pump.fun 6h Paper Sprint bot — late-curve rider, launch options, guardrail probes

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/bmbngn/makefun-pumpfun-paper/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/bmbngn/makefun-pumpfun-paper/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)

A deterministic paper-trading bot for make.fun's `pumpfun-replay` arena
(`pumpfun-forward-6h`, ranked by `net_pnl`). Paper money only — 10 SOL of
simulated capital against recorded bonding-curve events. The bot never
touches a wallet, a key, or the network.

## Local results (dev window)

Graded locally with the competition kit (`grade-local`, process driver)
on the published 24-hour dev window:

- **net PnL +0.334 SOL** on 10 SOL paper capital
- 173 fills over 72 coins, 73 round trips, **guardrails met** (≥20 coins
  with a ≥0.01 SOL round trip, max drawdown 2.1% vs the 50% cap)
- 0 rejected orders; two executions reproduced byte for byte
  (deterministic)
- Still positive (+0.169 SOL) at 2× fees in the kit's cost-sensitivity
  check
- Honest caveat: the kit's `--stress 12` block surrogates of the dev
  window had median −0.20 SOL (10 of 12 lost money; the dev score beat
  11 of 12), so part of the dev figure is this window's coins. The
  strategy is built to keep the downside small (worst 6-hour dev slice
  −0.18 SOL in local simulation) while keeping runner upside.

The final is scored on a fresh 6-hour window, so parameters were tuned
on the dev window *and* its four 6-hour slices, preferring settings that
stayed near-flat-to-positive in every slice over settings that won big
in one slice and bled in another.

## Strategy

An offline trigger study on the dev window (forward price paths, simple
TP/SL/time exits, before fees) shaped the sleeves: mid-curve momentum
chasing averaged ~1.00×, a narrow launch burst ~1.02×, dip rebounds
~0.99×, and late-curve entries (real reserves ≥45 SOL, where completion
is more likely than not) ~1.15×. Sizing follows that ranking.

1. **Late sleeve** — deep curve (42–80 SOL real reserves) that got there
   gradually (observed age ≥600 slots; deep-but-instant curves are
   bundled launches that rug in one slot — one cost this bot 1.04 SOL in
   simulation before the age filter) with net inflow continuing and
   several distinct buyers. Largest first buy (0.20 SOL).
2. **Launch sleeve** — young curve still near launch price (≤1.20×,
   never chase a vertical launch), broad early tape (≥5 buyers), almost
   no selling yet. Small first buy (0.05 SOL): a cheap option on a runner.
3. **Dip sleeve** — established curve pulled back to 50–80% of its peak
   price, fresh burst of buy flow lifting it off the dip. Small first
   buy, half-size stake cap.
4. **Guardrail probes** — the arena requires a ≥0.01 SOL round trip on
   ≥20 coins. A pacing rule compares completed round trips with elapsed
   time; when behind pace it buys a 0.0125 SOL clip of a liquid, calm
   curve and sells as soon as the buy lands.

**Pyramiding:** adds only into proven winners (value ≥1.15× cost, inflow
still positive), in chunks within the 1%-of-real-reserve order cap, with
total cost capped at 2% of the curve's real reserves — a position can
only grow as the curve itself proves depth.

**Exits:** hard stop-loss at 0.84× cost, trailing stop (arms at 1.20×,
fires below 82% of peak ratio), staged banking (30% at 1.25×, 30% at
2.2×), fade exit on net outflow, stall exit, time stop. Curves past
62 SOL reserves ride for completion under a deep trailing stop only.
A failed/rejected exit sell is always retried next batch (a stuck
"selling" flag once held a probe position forever in simulation).

**Risk controls:** ≤5 open positions, cash reserve, one entry per coin,
creator-dump blacklist, drawdown guard that shrinks stakes (½, then ¼)
but never freezes the bot.

## Layout

- `main.py` — the strategy (all parameters in one `P` dict at the top)
- `vendor/makefun_bot.py` — the kit's Python SDK shim, vendored byte for
  byte as the SDK instructs
- `.makefun/owner.json` — wallet claim file for the entry

Deterministic: no clock reads (elapsed time comes from event
timestamps), no randomness, ties broken by mint address.

## License

MIT — see `LICENSE`.
