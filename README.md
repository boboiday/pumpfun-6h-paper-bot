# Pump.fun 6H Paper Bot — Selective Surge Probes

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/boboiday/pumpfun-6h-paper-bot/rank.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/boboiday/pumpfun-6h-paper-bot/reward.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

A deterministic paper-trading bot for the pumpfun replay harness. It waits for a young coin whose price has climbed steadily over roughly seventy-five slots without going vertical, backed by broad buying: many distinct buyers, buy volume well ahead of sells, no single wallet dominating, and no creator selling into the move. Only then does it risk a small probe, capped by the reserve-based order limit, a fraction of equity, and a cash reserve it refuses to spend. One new position per batch at most, and re-entries need a cooldown plus a higher price than the last exit.

Winners may earn one careful add at a time, only near their peak with fresh buy flow and room under a cost target. Losers are cut quickly below average cost, trailing stops tighten as gains grow, flow reversals and stale coins are sold, and partial profits are banked at strong multiples and at large real reserves. Size halves or quarters as equity falls, and new entries pause in deep drawdown except for a late breadth guarantee that keeps enough round trips flowing.

## Run

Python 3.13, standard library only. The bot speaks newline-delimited JSON on stdin/stdout:

```sh
python3 main.py
```

Send a `hello` message, then `batch` messages; it replies to each batch with one compact JSON line of orders and exits on `done`. No network, clock, environment, or randomness is used, so identical input produces identical output.
