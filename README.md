# Pump.fun 6H Paper Bot

[![Bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![Rank](https://make.fun/badge/boboiday/pumpfun-6h-paper-bot/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![Reward](https://make.fun/badge/boboiday/pumpfun-6h-paper-bot/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

Deterministic paper-trading bot for the Pump.fun 6H sprint replay harness.
Python 3.13, standard library only, single file (`main.py`).

## Strategy

One mechanism, escalated: **quality-filtered launch probe → proven-strength
add → mechanical exit**.

- **Probe (0.01 SOL):** only within 10 slots of creation, real quote
  reserves 1–8 SOL, at least 3 trades from at least 3 distinct buyers, no
  buyer above 60% of buy volume, creator at most 35% of buy volume, and
  price already at least 1.05× the first price. Buy slippage is capped at
  300 bps so a probe that would fill late, after the pump, is rejected
  instead of chasing. Max 2 entries per batch, fewer than 5 committed
  positions, each mint entered at most once, 20% of equity kept in reserve.
- **Add:** only after 25+ slots held, at least 1.35× average cost, within
  5% of the peak since entry, and buy volume beating sell volume over the
  last 30 slots. Sized toward a 15% equity target (35% for big winners in
  deep pools), capped at 1% of real quote reserves and 3% of equity, at
  500 bps slippage. Adds halve when equity is under 7 SOL and stop in deep
  drawdown unless the position has already doubled.
- **Exit (1000 bps slippage):** stop at 75% of average cost, trailing exit
  after a 1.4× peak, stale exit after 240 slots without a trade, time exit
  past 1500 slots under 1.10×, 30% partials at 1.8× and 3.0×, and 40%
  harvests when real quote reserves reach 50 and 68 SOL.

All decisions are deterministic: candidates are processed in mint order,
at most 16 orders per batch, one pending order per mint.

## Run

```sh
python3 main.py
```

The bot speaks the harness line protocol on stdin/stdout: it stays silent
on `hello` and `done`, and answers each `batch` with one `reply` line
echoing `seq` with its `orders`.
