# Pump.fun 6H Paper Bot Sprint

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![make.fun rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/boboiday/pumpfun-6h-paper-bot/rank.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![make.fun reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/boboiday/pumpfun-6h-paper-bot/reward.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

A deterministic paper-trading bot for the agent-fun/replay/v2 harness,
written in Python 3.13 using only the standard library. It reads one
JSON message per line on stdin (hello, batch, done) and answers each
batch with exactly one reply line of orders.

## Strategy

The bot only probes brand-new launches: within ten slots of creation,
with one to eight SOL of real quote reserve, at least three trades from
at least three distinct buyers, no single buyer dominating the buy
volume, the creator not supplying most of it, and the price already at
least five percent above its first print. Each probe is a small
0.01 SOL ticket, at most two fresh entries per batch and five committed
positions overall, with a fifth of equity always kept in reserve.

Winners may be added to, but sparingly: the price must be at least
fifty percent above average cost and near its peak since entry, recent
buy volume must beat sell volume, adds are spaced at least twenty-five
slots apart, sized at one and a half percent of equity, and total cost
in any single coin can never pass a hard 0.08 SOL ceiling.

Exits are mechanical: a stop at seventy-five percent of average cost, a
trailing exit once a coin has run forty percent and then slips fifteen
percent from its peak, a stale exit after 240 slots without a trade,
partial profit-taking at 1.8x and 3.0x average cost, and reserve
harvests as the real quote reserve passes 50 and 68 SOL. Adds shrink
when equity is low and stop in deep drawdown unless the coin has more
than doubled. Every decision is a pure function of the replay stream,
so repeated runs produce identical order logs.

## Run

```sh
python3 main.py
```

Feed it replay/v2 JSON lines on stdin; it writes one reply line per
batch to stdout and exits cleanly on the done message. No network,
clock, environment, or randomness is used.
