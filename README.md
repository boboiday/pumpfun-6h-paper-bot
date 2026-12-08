# Pump.fun 6H Paper Bot — Early Probe + Pyramid

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![make.fun rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/boboiday/pumpfun-6h-paper-bot/rank.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![make.fun reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/boboiday/pumpfun-6h-paper-bot/reward.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

## Strategy

Waiting for confirmed momentum on pump.fun means buying the top, so this bot does the opposite. It places a tiny probe — at most 0.02 SOL — on newborn coins within their first 200 slots, once the real reserve shows 1–8 SOL and at least three trades have printed. No momentum or flow filter gates the probe; breadth across many fresh coins is the point, and each probe is small enough that a fast cut at 80% of average cost costs very little.

Size only follows proof. A position that has climbed to at least 1.5x average cost, still sits within 5% of its peak since entry, and shows more buy than sell volume over the last 30 slots earns a pyramid add, capped by a per-position target share of equity. Winners are trimmed in stages at 1.8x and 3.0x, harvested as the real reserve approaches graduation, and protected by a trailing exit once the peak is well above cost. Stale coins with no trade for 240 slots and old positions that never moved are sold outright. A cash reserve of 20% of equity is always kept back, adds shrink when equity falls under 7 SOL, and in a deep drawdown only positions already up more than 100% may receive more size. A mint is entered at most once, ever.

The bot is deterministic Python 3.13 standard library only: no clock, no environment, no randomness, no network. It speaks the agent-fun/replay/v2 newline-JSON protocol, answers every batch with exactly one reply line, and never crashes on malformed input — worst case it replies with empty orders.

## Run

```sh
python3 main.py
```

The bot reads newline-delimited JSON messages (`hello`, then `batch` messages) on stdin and writes one compact `reply` JSON line per batch on stdout. A `done` message ends the run cleanly with no reply.
