# Pump.fun 6H Paper Bot

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![leaderboard rank](https://make.fun/badge/boboiday/pumpfun-6h-paper-bot/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/boboiday/pumpfun-6h-paper-bot/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

Deterministic Python 3.13 standard-library paper-trading bot for the
`u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8` bounty.

## Strategy

One mechanism, escalated in stages:

1. **Probe** — small entries (at most two per batch, at most five committed
   positions) into young coins (age at most 200 slots) with 1–8 SOL of real
   quote reserves and at least three trades. Probe size is capped by 1% of
   real quote reserves, 0.02 SOL, and 0.4% of equity, while keeping a 20%
   equity cash reserve.
2. **Add** — only to held winners at least 1.5x average cost, near their
   peak, with buy volume above sell volume over the last 30 slots, sized
   toward a 15% equity target (35% for positions above 2x in deep pools).
3. **Exit** — stop at 80% of average cost, trail from peaks above 1.4x,
   leave stale or long-held flat positions, take 30% partials at 1.8x and
   3.0x, and harvest 40% as real quote reserves reach 50 and 68 SOL.

All sizing respects pending orders, free cash, per-mint pending limits, and
a 16-order batch cap. Identical input produces identical output.

## Run

```sh
python3 main.py
```

The bot reads newline-delimited JSON messages on stdin (`hello`, `batch`,
`done`) and writes one JSON reply per batch on stdout.
