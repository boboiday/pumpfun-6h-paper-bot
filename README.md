# Pump.fun 6H Paper Bot Sprint

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/boboiday/pumpfun-6h-paper-bot/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/boboiday/pumpfun-6h-paper-bot/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

A deterministic paper-trading bot for the make.fun Pump.fun 6H sprint
harness. One mechanism, escalated three ways: probe fresh momentum early,
add only to proven winners, and exit mechanically.

## Strategy

- **Probe entries:** at most two per batch, only for coins touched in the
  batch, aged at most 200 slots, with 1–8 SOL of real quote reserves and
  at least three trades. Each coin is entered at most once, sized at the
  smallest of the per-order cap (1% of real quote reserves), 0.02 SOL and
  0.4% of equity, while keeping 20% of equity in reserve cash.
- **Adds:** only to held positions at least 25 slots after the last buy,
  trading at 1.5x average cost or better, within 5% of their peak, with
  buy flow beating sell flow over the last 30 slots. Adds target 15% of
  equity per position (35% for positions up over 100% in deep pools) and
  are capped at 3% of equity per order. Adds halve below 7 SOL equity and
  stop entirely in a drawdown over 35%, except for positions up over 100%.
- **Exits:** full exit at 80% of average cost, a trailing exit once a coin
  has peaked at 1.4x cost and fallen to 85% of that peak, a stale exit
  after 240 slots without a trade, and an old-position exit after 1500
  slots below 1.10x cost. Partial sales take 30% at 1.8x and 3.0x cost,
  and harvest 40% when real quote reserves reach 50 and 68 SOL.
- **Protocol:** every u64 field (capital, reserves, quote amounts, cash,
  position sizes and costs, fill amounts) arrives as a decimal string and
  is parsed with `int()`. Replies carry exactly `type`, `seq` and
  `orders`; buy and sell amounts are sent back as decimal strings. The bot
  is fully deterministic: identical input produces identical orders.

## Run

```sh
python3 main.py
```

The bot reads newline-delimited JSON messages (`hello`, `batch`, `done`)
on stdin and writes one JSON reply per message on stdout. Python 3.13
standard library only; no network access is used.
