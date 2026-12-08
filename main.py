#!/usr/bin/env python3
"""Breadth surge pyramid paper-trading bot for agent-fun/replay/v2.

Deterministic, stdlib only, no network, no clock, no randomness.
Reads newline JSON on stdin, writes one compact reply per batch.
"""
import json
import math
import sys
from collections import deque

SOL = 1_000_000_000
MIN_ORDER = SOL // 100          # 0.01 SOL
BUY_SLIPPAGE_BPS = 2000
SELL_SLIPPAGE_BPS = 3500


def as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Mint:
    __slots__ = (
        "mint", "created_slot", "creator", "vq", "vt", "rq", "rt",
        "complete", "first_price", "peak_price", "last_trade_slot",
        "history", "flow", "entries", "last_exit_slot", "last_exit_price",
        "tp1_done", "tp2_done", "harvest1_done", "harvest2_done",
        "peak_since_entry", "holding_since", "last_sample_slot",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.created_slot = slot
        self.creator = None
        self.vq = 0
        self.vt = 0
        self.rq = 0
        self.rt = 0
        self.complete = False
        self.first_price = None
        self.peak_price = None
        self.last_trade_slot = slot
        self.history = deque()   # (slot, price), sampled, ~400 slots
        self.flow = deque()      # (slot, quote_lamports, is_buy, user), ~200 slots
        self.entries = 0
        self.last_exit_slot = None
        self.last_exit_price = None
        self.tp1_done = False
        self.tp2_done = False
        self.harvest1_done = False
        self.harvest2_done = False
        self.peak_since_entry = None
        self.holding_since = None
        self.last_sample_slot = None

    def price(self):
        if self.vq > 0 and self.vt > 0:
            return self.vq / self.vt
        return None

    def set_reserves(self, msg, real_quote=True):
        self.vq = as_int(msg.get("virtual_quote_reserves"), self.vq)
        self.vt = as_int(msg.get("virtual_token_reserves"), self.vt)
        if real_quote:
            self.rq = as_int(msg.get("real_quote_reserves"), self.rq)
        self.rt = as_int(msg.get("real_token_reserves"), self.rt)

    def observe_price(self, slot):
        p = self.price()
        if p is None:
            return None
        if self.first_price is None:
            self.first_price = p
        if self.peak_price is None or p > self.peak_price:
            self.peak_price = p
        if self.last_sample_slot is None or slot - self.last_sample_slot >= 5:
            self.history.append((slot, p))
            self.last_sample_slot = slot
            while self.history and self.history[0][0] < slot - 400:
                self.history.popleft()
        return p

    def price_ago(self, slot, back):
        """Price about `back` slots ago; earliest sample if history is shorter."""
        if not self.history:
            return None
        target = slot - back
        chosen = self.history[0][1]
        for s, p in self.history:
            if s <= target:
                chosen = p
            else:
                break
        return chosen

    def window(self, slot, back):
        """(buy_quote, sell_quote, trades, buyers set, per-user buy, creator_sold)"""
        buy = sell = trades = 0
        buyers = set()
        per_user = {}
        creator_sold = False
        cutoff = slot - back
        for s, quote, is_buy, user in self.flow:
            if s < cutoff:
                continue
            trades += 1
            if is_buy:
                buy += quote
                if user is not None:
                    buyers.add(user)
                    per_user[user] = per_user.get(user, 0) + quote
            else:
                sell += quote
                if self.creator is not None and user == self.creator:
                    creator_sold = True
        return buy, sell, trades, buyers, per_user, creator_sold


class Bot:
    def __init__(self):
        self.capital = 10 * SOL
        self.max_open = 5
        self.max_order_bps = 100
        self.max_orders = 16
        self.tx_fee = 0
        self.mints = {}
        self.positions = {}      # mint -> (token_amount, cost_lamports)
        self.cash = self.capital
        self.pending = {}        # client_id -> dict(mint, side, quote)
        self.pending_by_mint = {}
        self.seq_counter = 0
        self.first_slot = None
        self.peak_equity = float(self.capital)
        self.round_trips = 0
        self.last_prune_slot = 0

    # ---------- protocol state updates ----------

    def on_hello(self, msg):
        capital = msg.get("capital") or {}
        self.capital = as_int(capital.get("lamports"), self.capital)
        self.cash = self.capital
        self.peak_equity = float(self.capital)
        caps = msg.get("caps") or {}
        self.max_open = as_int(caps.get("max_open_positions"), self.max_open)
        self.max_order_bps = as_int(
            caps.get("max_order_bps_of_real_reserve"), self.max_order_bps)
        self.max_orders = as_int(caps.get("max_orders_per_batch"), self.max_orders)
        fees = msg.get("fees") or {}
        self.tx_fee = (as_int(fees.get("base_fee_lamports"))
                       + as_int(fees.get("priority_fee_lamports")))

    def state(self, mint, slot):
        st = self.mints.get(mint)
        if st is None:
            st = Mint(mint, slot)
            self.mints[mint] = st
        return st

    def on_batch_state(self, msg):
        slot = as_int(msg.get("slot"))
        if self.first_slot is None:
            self.first_slot = slot
            self.last_prune_slot = slot
        touched = set()

        for fill in msg.get("fills") or []:
            cid = fill.get("client_id")
            order = self.pending.pop(cid, None)
            if order is not None and self.pending_by_mint.get(order["mint"]) == cid:
                del self.pending_by_mint[order["mint"]]

        account = msg.get("account") or {}
        self.cash = as_int(account.get("cash_lamports"), self.cash)
        new_positions = {}
        for pos in account.get("positions") or []:
            mint = pos.get("mint")
            amount = as_int(pos.get("token_amount"))
            if mint and amount > 0:
                new_positions[mint] = (amount, as_int(pos.get("cost_lamports")))

        for mint, (amount, cost) in self.positions.items():
            if mint not in new_positions:
                st = self.mints.get(mint)
                if cost >= MIN_ORDER:
                    self.round_trips += 1
                if st is not None:
                    st.last_exit_slot = slot
                    p = st.price()
                    if p is not None:
                        st.last_exit_price = p
                    st.holding_since = None
                    st.peak_since_entry = None
                    st.tp1_done = st.tp2_done = False
                    st.harvest1_done = st.harvest2_done = False
        for mint in new_positions:
            st = self.state(mint, slot)
            if st.holding_since is None:
                st.holding_since = slot
                st.peak_since_entry = st.price()
        self.positions = new_positions

        for mark in msg.get("marks") or []:
            mint = mark.get("mint")
            if not mint:
                continue
            st = self.mints.get(mint)
            if st is None and mint not in self.positions:
                continue
            st = self.state(mint, as_int(mark.get("slot"), slot))
            st.set_reserves(mark)
            st.observe_price(slot)

        for event in msg.get("events") or []:
            kind = event.get("event")
            mint = event.get("mint")
            if not mint:
                continue
            eslot = as_int(event.get("slot"), slot)
            if kind == "CreateEvent":
                st = self.state(mint, eslot)
                st.created_slot = eslot
                st.creator = event.get("creator")
                st.set_reserves(event, real_quote=False)
                st.rq = 0
                st.last_trade_slot = eslot
                st.observe_price(eslot)
            elif kind == "TradeEvent":
                st = self.state(mint, eslot)
                if event.get("creator") is not None:
                    st.creator = event.get("creator")
                st.set_reserves(event)
                st.last_trade_slot = eslot
                st.flow.append((eslot, as_int(event.get("quote_amount")),
                                bool(event.get("is_buy")), event.get("user")))
                while st.flow and st.flow[0][0] < eslot - 200:
                    st.flow.popleft()
                st.observe_price(eslot)
                touched.add(mint)
            elif kind == "CompleteEvent":
                st = self.state(mint, eslot)
                st.complete = True

        for mint in self.positions:
            st = self.mints.get(mint)
            if st is not None:
                p = st.price()
                if p is not None and (st.peak_since_entry is None
                                      or p > st.peak_since_entry):
                    st.peak_since_entry = p

        if slot - self.last_prune_slot >= 1000:
            self.last_prune_slot = slot
            stale = [m for m, st in self.mints.items()
                     if m not in self.positions
                     and m not in self.pending_by_mint
                     and slot - st.last_trade_slot > 8000]
            for m in stale:
                del self.mints[m]
        return slot, touched

    # ---------- helpers ----------

    def equity(self):
        total = float(self.cash)
        for mint, (amount, cost) in self.positions.items():
            st = self.mints.get(mint)
            p = st.price() if st is not None else None
            total += amount * p if p is not None else float(cost)
        return total

    def free_cash(self):
        reserved = sum(o["quote"] + self.tx_fee
                       for o in self.pending.values() if o["side"] == "buy")
        return self.cash - reserved

    def committed(self):
        extra = sum(1 for o in self.pending.values()
                    if o["side"] == "buy" and o["mint"] not in self.positions)
        return len(self.positions) + extra

    def cap_for(self, st):
        return st.rq * self.max_order_bps // 10000

    def next_id(self):
        self.seq_counter += 1
        return "o%d" % self.seq_counter

    def place(self, orders, order, quote=0):
        orders.append(order)
        self.pending[order["client_id"]] = {
            "mint": order["mint"], "side": order["side"], "quote": quote}
        self.pending_by_mint[order["mint"]] = order["client_id"]

    def buy_order(self, orders, mint, quote):
        self.place(orders, {
            "side": "buy", "client_id": self.next_id(), "mint": mint,
            "quote_lamports": str(int(quote)),
            "max_slippage_bps": BUY_SLIPPAGE_BPS}, quote=int(quote))

    def sell_order(self, orders, mint, amount):
        self.place(orders, {
            "side": "sell", "client_id": self.next_id(), "mint": mint,
            "token_amount": str(int(amount)),
            "max_slippage_bps": SELL_SLIPPAGE_BPS})

    # ---------- strategy ----------

    def decide(self, slot, touched):
        orders = []
        equity = self.equity()
        if equity > self.peak_equity:
            self.peak_equity = equity
        drawdown = 0.0
        if self.peak_equity > 0:
            drawdown = max(0.0, 1.0 - equity / self.peak_equity)
        spendable = max(0, self.free_cash() - int(0.10 * equity))
        acted = set()

        # Exits first, every batch, over holdings.
        for mint in sorted(self.positions):
            if len(orders) >= self.max_orders:
                break
            if mint in self.pending_by_mint:
                continue
            st = self.mints.get(mint)
            if st is None or st.complete:
                continue
            amount, cost = self.positions[mint]
            price = st.price()
            if price is None or amount <= 0 or cost <= 0:
                continue
            avg = cost / amount
            peak = st.peak_since_entry or price
            buy30, sell30, _, _, _, _ = st.window(slot, 30)
            held_for = slot - st.holding_since if st.holding_since is not None else 0

            full = False
            if price <= 0.82 * avg:
                full = True
            elif peak >= 3.0 * avg and price <= 0.80 * peak:
                full = True
            elif peak >= 1.6 * avg and price <= 0.72 * peak:
                full = True
            elif sell30 > 2 * buy30 and sell30 > 0 and price < 0.90 * peak:
                full = True
            elif slot - st.last_trade_slot >= 240:
                full = True
            elif held_for > 2400 and price < 1.2 * avg:
                full = True

            if full:
                self.sell_order(orders, mint, amount)
                acted.add(mint)
                continue
            if not st.harvest1_done and st.rq >= 50 * SOL:
                st.harvest1_done = True
                part = amount * 40 // 100
                if part > 0:
                    self.sell_order(orders, mint, part)
                    acted.add(mint)
                continue
            if not st.harvest2_done and st.rq >= 68 * SOL:
                st.harvest2_done = True
                part = amount * 40 // 100
                if part > 0:
                    self.sell_order(orders, mint, part)
                    acted.add(mint)
                continue
            if not st.tp1_done and price >= 2.2 * avg:
                st.tp1_done = True
                part = amount * 25 // 100
                if part > 0:
                    self.sell_order(orders, mint, part)
                    acted.add(mint)
                continue
            if not st.tp2_done and price >= 3.5 * avg:
                st.tp2_done = True
                part = amount * 25 // 100
                if part > 0:
                    self.sell_order(orders, mint, part)
                    acted.add(mint)
                continue

        # Profit-gated adds next.
        for mint in sorted(self.positions):
            if len(orders) >= self.max_orders:
                break
            if mint in acted or mint in self.pending_by_mint:
                continue
            st = self.mints.get(mint)
            if st is None or st.complete:
                continue
            amount, cost = self.positions[mint]
            price = st.price()
            if price is None or amount <= 0 or cost <= 0:
                continue
            avg = cost / amount
            peak = st.peak_since_entry or price
            if price < 1.03 * avg or price < 0.92 * peak:
                continue
            buy30, sell30, _, _, _, _ = st.window(slot, 30)
            if buy30 <= sell30:
                continue
            gain = price / avg - 1.0
            target = 0.35 * equity if (gain > 0.50 and st.rq > 25 * SOL) \
                else 0.18 * equity
            if cost >= target:
                continue
            size = min(self.cap_for(st), int(target - cost), spendable)
            if drawdown > 0.30:
                size //= 2
            if size < MIN_ORDER:
                continue
            self.buy_order(orders, mint, size)
            spendable -= size + self.tx_fee
            acted.add(mint)

        # Entry candidates: only mints touched by this batch's trades.
        elapsed = slot - self.first_slot if self.first_slot is not None else 0
        relaxed = elapsed > 20000 and self.round_trips < 25
        mom_needed = 0.10 if relaxed else 0.15
        ratio_needed = 2.0 if relaxed else 2.5
        candidates = []
        for mint in touched:
            if mint in self.positions or mint in self.pending_by_mint:
                continue
            st = self.mints.get(mint)
            if st is None or st.complete or st.entries >= 2:
                continue
            if not (7 * SOL // 10 <= st.rq <= 48 * SOL):
                continue
            if slot - st.created_slot > 6000:
                continue
            price = st.price()
            if price is None or st.first_price is None:
                continue
            if price > 6.0 * st.first_price:
                continue
            if st.last_exit_slot is not None:
                if slot - st.last_exit_slot < 150:
                    continue
                if st.last_exit_price and price < 1.10 * st.last_exit_price:
                    continue
            cap = self.cap_for(st)
            if cap < MIN_ORDER:
                continue
            old75 = st.price_ago(slot, 75)
            old25 = st.price_ago(slot, 25)
            if not old75 or not old25:
                continue
            mom75 = price / old75 - 1.0
            mom25 = price / old25 - 1.0
            if mom75 < mom_needed or mom25 < 0.05:
                continue
            buy75, sell75, trades, buyers, per_user, creator_sold = \
                st.window(slot, 75)
            if buy75 < 6 * SOL // 10:
                continue
            if buy75 < ratio_needed * max(sell75, 1):
                continue
            if len(buyers) < 5 or trades < 8:
                continue
            if per_user and max(per_user.values()) > 0.65 * buy75:
                continue
            if creator_sold:
                continue
            net_sol = max(buy75 - sell75, 0) / SOL
            # Breadth matters: many distinct buyers beat one loud wallet.
            score = math.log1p(net_sol) + mom75 + 0.08 * len(buyers)
            candidates.append((score, mint, cap))
        candidates.sort(key=lambda item: (-item[0], item[1]))

        # Rotation: full book, strong candidate, weakest holding down >= 8%.
        if candidates and self.committed() >= self.max_open \
                and len(orders) < self.max_orders:
            weakest = None
            weakest_ratio = 1.0
            for mint in sorted(self.positions):
                if mint in acted or mint in self.pending_by_mint:
                    continue
                st = self.mints.get(mint)
                if st is None or st.complete:
                    continue
                amount, cost = self.positions[mint]
                price = st.price()
                if price is None or amount <= 0 or cost <= 0:
                    continue
                ratio = price / (cost / amount)
                if ratio < weakest_ratio:
                    weakest_ratio = ratio
                    weakest = mint
            if weakest is not None and weakest_ratio <= 0.92:
                self.sell_order(orders, weakest, self.positions[weakest][0])
                acted.add(weakest)

        # Entries last, at most two new positions per batch.
        new_entries = 0
        for score, mint, cap in candidates:
            if new_entries >= 2 or len(orders) >= self.max_orders:
                break
            if self.committed() >= self.max_open:
                break
            if mint in acted or mint in self.pending_by_mint:
                continue
            probe = min(cap, max(12 * SOL // 100, int(0.025 * equity)))
            if drawdown > 0.42:
                probe = min(cap, max(MIN_ORDER, min(probe, 3 * SOL // 100)))
            elif drawdown > 0.30:
                probe //= 2
            probe = min(probe, spendable)
            if probe < MIN_ORDER:
                continue
            st = self.mints[mint]
            st.entries += 1
            st.tp1_done = st.tp2_done = False
            st.harvest1_done = st.harvest2_done = False
            st.peak_since_entry = st.price()
            self.buy_order(orders, mint, probe)
            spendable -= probe + self.tx_fee
            acted.add(mint)
            new_entries += 1
        return orders

    def on_batch(self, msg):
        slot, touched = self.on_batch_state(msg)
        try:
            orders = self.decide(slot, touched)
        except Exception:
            orders = []
        return {"type": "reply", "seq": msg.get("seq"), "orders": orders}


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "hello":
            try:
                bot.on_hello(msg)
            except Exception:
                pass
        elif kind == "batch":
            try:
                reply = bot.on_batch(msg)
            except Exception:
                reply = {"type": "reply", "seq": msg.get("seq"), "orders": []}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
