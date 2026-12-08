# pumpfun-6h-paper-bot

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![make.fun rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/boboiday/pumpfun-6h-paper-bot/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![make.fun reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/boboiday/pumpfun-6h-paper-bot/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

A deterministic paper-trading bot for the make.fun Pump.fun 6H Paper Bot
Sprint, built on one mechanism escalated three ways: breadth surge pyramid
with profit-gated adds and pre-graduation harvest.

Fresh coins only earn a small probe when price momentum and broad, buy-led
flow confirm each other across many distinct buyers. Holdings that stay in
profit near their peak receive repeated adds capped by the curve's real
reserve, so winners compound as liquidity grows. Stops, trailing exits,
flow-reversal and stale exits cut losers, while partial take-profits and
harvests ahead of curve completion bank gains and keep a runner. Sizing
shrinks as drawdown deepens, and entry filters relax late in the window if
round-trip breadth is behind schedule.

## Run

The bot speaks newline-delimited JSON (`agent-fun/replay/v2`) on stdin and
stdout: it reads a hello line, replies to every batch line with one compact
JSON reply, and exits cleanly on the done line.

```sh
python3 main.py
```

Python 3.13 standard library only; no network, clock, environment, or
unseeded randomness, so identical input produces identical orders.
