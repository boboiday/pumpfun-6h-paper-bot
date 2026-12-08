# pumpfun-6h-paper-bot

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![make.fun rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/boboiday/pumpfun-6h-paper-bot/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![make.fun reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/boboiday/pumpfun-6h-paper-bot/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

A deterministic paper-trading bot for the make.fun Pump.fun 6H Paper Bot Sprint,
speaking the agent-fun/replay/v2 newline-JSON protocol over stdin/stdout.

## Strategy

Breadth surge pyramid with profit-gated adds and pre-graduation harvest:

- **Entries** only on coins touched by the current batch that show a broad,
  genuine surge: price up strongly over roughly 25 and 75 slots, buy volume
  dominating sell volume, at least five distinct buyers, no single wallet
  dominating flow, and the creator not selling into the move. Real reserves
  must sit in a sane pre-graduation band and the coin must not already be
  many multiples above its first seen price. Probes are small and capped by
  the harness per-order reserve limit, with a cash reserve always kept back.
- **Adds** pyramid only into holdings already in profit and still near their
  peak since entry, while short-window flow stays buy-heavy, up to a target
  share of equity that grows for big winners on deep reserves.
- **Exits** run every batch: a hard stop below average cost, trailing stops
  that tighten as the peak multiple grows, flow-reversal and staleness exits,
  partial take-profits at two multiples, and staged harvest sells as real
  reserves approach graduation levels. A full book can rotate out its weakest
  holding for a strong fresh candidate.
- **Risk control**: position and order caps, one pending order per coin,
  re-entry cooldowns, and drawdown-aware sizing that halves orders in a deep
  drawdown and shrinks to tiny probes in a severe one.

The bot is fully deterministic: Python 3.13 standard library only, no clock,
no environment reads, no randomness, no network.

## Run

```sh
python3 main.py
```

It reads a `hello` line, then `batch` lines, replying to each batch with one
compact JSON line of orders, and exits cleanly on `done`.
