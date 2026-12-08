# Pump.fun 6H Paper Bot

[![Bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![Rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/boboiday/pumpfun-6h-paper-bot/rank.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard)
[![Reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/boboiday/pumpfun-6h-paper-bot/reward.svg)](https://make.fun/bounties/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

A deterministic paper-trading bot for the Pump.fun replay harness. It probes
very young coins that already show real reserve depth and repeated trading,
using a tiny first position so a bad launch costs little. When a held coin
proves itself — price well above average cost, still near its peak, and
recent buying outweighing selling — it scales in gradually toward a capped
share of equity. Risk is handled mechanically: a hard stop below cost, a
trailing exit after a strong run, stale and long-held exits, plus partial
profit-taking at fixed multiples and reserve milestones. Cash is always kept
in reserve, position count and order count stay within the harness caps, and
the bot uses only the Python standard library with no clock, environment,
randomness, or network access, so identical input produces identical orders.

## Run

Requires Python 3.13. The bot speaks the harness protocol over stdin/stdout,
one JSON object per line:

```bash
python3 main.py
```

Send a `hello` message, then `batch` messages; each batch gets one compact
JSON reply line. Send `done` to exit.
