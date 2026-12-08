# Pump.fun 6H Paper Bot

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/boboiday/pumpfun-6h-paper-bot/rank.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/boboiday/pumpfun-6h-paper-bot/reward.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

A deterministic, stdlib-only Python paper-trading bot for the make.fun
Pump.fun 6H sprint (`u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8`).

## Strategy

One mechanism, escalated three ways: probe small, scale only into confirmed
strength, and bank/exit fast.

- **Probe:** fresh coins (age ≤ 200 slots) with 1–8 SOL of real quote
  reserves and at least 3 trades get a 0.01 SOL probe — at most 2 entries
  per batch, at most 5 committed positions, candidates taken in mint order
  with no reserve ranking. A 20%-of-equity cash buffer is always kept.
- **Scale:** adds only after 25 slots, only when price is ≥ 1.35× average
  cost, within 5% of the peak *since entry*, and 30-slot buy volume beats
  sell volume. Size is capped by 1% of real quote reserves, 3% of equity,
  room to a 15% target (35% when up over 100% in deep liquidity), and
  spendable cash. Adds halve below 7 SOL equity and stop in deep drawdown
  unless the position is already up over 100%.
- **Exit:** full exit at ≤ 75% of average cost; trailing exit when the
  peak since entry reached ≥ 1.4× cost and price gives back to ≤ 85% of
  that peak; stale exit after 240 slots without a trade; age exit after
  1500 slots if still under 1.10×. Partials bank 30% at 1.8× and 3.0×, and
  40% harvests fire as real quote reserves cross 50 and 68 SOL.

The peak used for trailing is `peak_since_entry`: it is set to the current
price when a position first appears, updates only while the position is
held, and resets on full exit — pre-entry prices never trigger an exit.

## Run

```sh
python3 main.py
```

The bot speaks the harness protocol on stdin/stdout: it stays silent on
`hello` and `done` (exiting on `done`) and answers each `batch` with one
`reply` line echoing `seq` and carrying its `orders`. No network, no
third-party packages, fully deterministic.
