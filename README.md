# Pump.fun 6H Paper Bot

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/boboiday/pumpfun-6h-paper-bot/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/boboiday/pumpfun-6h-paper-bot/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

Deterministic paper-trading bot for the make.fun bounty
`u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8`, built by boboiday
in the `pumpfun-6h-paper-bot` repository.

## Strategy

- Reads the hello line silently, answers each batch with exactly one reply
  echoing that batch's seq, and exits silently on done.
- Probes young coins (age at most 200 slots, 1–8 SOL real quote reserves,
  at least 3 trades) with tiny entries capped at 0.02 SOL, at most two per
  batch and five committed mints at a time.
- Adds only into proven winners: at least 1.5x average cost, near peak,
  buy flow ahead of sell flow, sized toward a 15% equity target (35% for
  strong runners above 25 SOL reserves).
- Exits on a drop to 80% of average cost, a trailing stop from a 1.4x peak,
  240 slots without a trade, or a long-held position under 1.10x; takes
  30% partials at 1.8x and 3.0x and harvests 40% at 50/68 SOL reserves.
- Keeps a 20% equity cash reserve, halves adds under 7 SOL equity, and
  restricts adds after a drawdown deeper than 35%.

## Run

```bash
python3 main.py
```

The bot speaks newline-delimited JSON on stdin/stdout using only the
Python 3.13 standard library, with no network access and fully
deterministic output.
