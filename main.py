#!/usr/bin/env python3
"""Breadth surge pyramid paper-trading bot for agent-fun/replay/v2.

Deterministic, standard-library only. Confirmed flow surges earn a small
probe, profitable holdings receive capped pyramid adds as the curve grows,
and trailing / flow / stale exits plus pre-graduation harvests protect the
compounding. No clock, environment, randomness, or network access.
"""

import json
import math
import sys
from collections import deque

SOL = 1_000_000_000
MIN_ORDER = SOL // 100  # 0.01 SOL


def as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Mint:
    __slots__ = (
        "created_slot", "creator", "vq", "vt", "rq", "rt", "complete",
        "first_price", "peak_price", "last_trade_slot", "last_seen_slot",
        "prices", "flow", "entry_count", "last_exit_slot", "last_exit_price",
        "tp1_done", "tp2_done", "harvest1_done", "harvest2_done",
        "peak_since_entry", "holding_since",
    )

    def __init__(self, slot):
        self.created_slot = slot
        self.creator = None
        self.vq = 0
        self.vt = 0
        self.rq = 0
        self.rt = 0
        self.complete = False
        self.first_price = None
        self.peak_price = None
        self.last_trade_slot = None
        self.last_seen_slot = slot
        self.prices = deque()
        self.flow = deque()
        self.entry_count = 0
        self.last_exit_slot = None
        self.last_exit_price = None
        self.tp1_done = False
        self.tp2_done = False
        self.harvest1_done = False
        self.harvest2_done = False
        self.peak_since_entry = None
        self.holding_since = None

    def price(self):
        if self.vq > 0 and self.vt > 0:
            return self.vq / self.vt
        return None

    def set_reserves(self, event, slot, real_quote=True):
        self.vq = as_int(event.get("virtual_quote_reserves"), self.vq)
        self.vt = as_int(event.get("virtual_token_reserves"), self.vt)
        if real_quote and "real_quote_reserves" in event:
            self.rq = as_int(event.get("real_quote_reserves"), self.rq)
        if "real_token_reserves" in event:
            self.rt = as_int(event.get("real_token_reserves"), self.rt)
        self.last_seen_slot = slot
        price = self.price()
        if price is not None and price > 0:
            if self.first_price is None:
                self.first_price = price
            if self.peak_price is None or price > self.peak_price:
                self.peak_price = price
            if not self.prices or slot - self.prices[-1][0] >= 5:
                self.prices.append((slot, price))
            while self.prices and self.prices[0][0] < slot - 400:
                self.prices.popleft()
        return price

    def price_ago(self, slot, window):
        if not self.prices:
            return self.first_price
        target = slot - window
        chosen = None
        for sample_slot, sample_price in self.prices:
            if sample_slot <= target:
                chosen = sample_price
            else:
                break
        if chosen is None:
            chosen = self.prices[0][1]
        return chosen

    def flow_stats(self, slot, window):
        buy_vol = 0
        sell_vol = 0
        trades = 0
        buyers = {}
        creator_sold = False
        cutoff = slot - window
        for trade_slot, quote, is_buy, user in self.flow:
            if trade_slot < cutoff:
                continue
            trades += 1
            if is_buy:
                buy_vol += quote
                if user is not None:
                    buyers[user] = buyers.get(user, 0) + quote
            else:
                sell_vol += quote
                if self.creator is not None and user == self.creator:
                    creator_sold = True
        top_share = 0.0
        if buy_vol > 0 and buyers:
            top_share = max(buyers.values()) / buy_vol
        return buy_vol, sell_vol, trades, len(buyers), top_share, creator_sold

    def reset_holding_flags(self):
        self.tp1_done = False
        self.tp2_done = False
        self.harvest1_done = False
        self.harvest2_done = False
        self.peak_since_entry = None
        self.holding_since = None


class Bot:
    def __init__(self):
        self.capital = 10 * SOL
        self.max_positions = 5
        self.max_order_bps = 100
        self.max_orders = 16
        self.tx_fee = 0
        self.mints = {}
        self.pending = {}  # client_id -> dict(mint, side, amount, slot)
        self.positions = {}  # mint -> (token_amount, cost_lamports)
        self.prev_positions = {}
        self.cash = self.capital
        self.equity = float(self.capital)
        self.peak_equity = float(self.capital)
        self.first_slot = None
        self.round_trips = 0
        self.order_seq = 0
        self.last_prune_slot = None

    def mint(self, name, slot):
        state = self.mints.get(name)
        if state is None:
            state = Mint(slot)
            self.mints[name] = state
        return state

    def next_id(self):
        self.order_seq += 1
        return "o%d" % self.order_seq

    def pending_mints(self):
        return {order["mint"] for order in self.pending.values()}

    def free_cash(self):
        reserved = 0
        for order in self.pending.values():
            if order["side"] == "buy":
                reserved += order["amount"] + self.tx_fee
        return self.cash - reserved

    def handle_hello(self, msg):
        capital = msg.get("capital") or {}
        self.capital = as_int(capital.get("lamports"), 10 * SOL)
        self.cash = self.capital
        self.equity = float(self.capital)
        self.peak_equity = float(self.capital)
        caps = msg.get("caps") or {}
        self.max_positions = as_int(caps.get("max_open_positions"), 5) or 5
        self.max_order_bps = as_int(
            caps.get("max_order_bps_of_real_reserve"), 100) or 100
        self.max_orders = as_int(caps.get("max_orders_per_batch"), 16) or 16
        fees = msg.get("fees") or {}
        self.tx_fee = (as_int(fees.get("base_fee_lamports"))
                       + as_int(fees.get("priority_fee_lamports")))

    def update_state(self, msg):
        slot = as_int(msg.get("slot"))
        if self.first_slot is None:
            self.first_slot = slot
        touched = set()

        for fill in msg.get("fills") or []:
            if isinstance(fill, dict):
                self.pending.pop(fill.get("client_id"), None)
        # Safety valve: an order whose fill never arrives must not wedge a
        # mint or its reserved cash for the rest of the window.
        expired = [cid for cid, order in self.pending.items()
                   if slot - order.get("slot", slot) > 120]
        for cid in expired:
            del self.pending[cid]

        for event in msg.get("events") or []:
            if not isinstance(event, dict):
                continue
            name = event.get("mint")
            if not name:
                continue
            event_slot = as_int(event.get("slot"), slot)
            state = self.mint(name, event_slot)
            kind = event.get("type")
            if kind == "CreateEvent":
                state.created_slot = event_slot
                if event.get("creator") is not None:
                    state.creator = event.get("creator")
                state.set_reserves(event, event_slot, real_quote=False)
                state.rq = as_int(event.get("real_quote_reserves"), 0)
            elif kind == "TradeEvent":
                if event.get("creator") is not None:
                    state.creator = event.get("creator")
                state.set_reserves(event, event_slot)
                state.last_trade_slot = event_slot
                state.flow.append((
                    event_slot,
                    as_int(event.get("quote_amount")),
                    bool(event.get("is_buy")),
                    event.get("user"),
                ))
                while state.flow and state.flow[0][0] < event_slot - 200:
                    state.flow.popleft()
                touched.add(name)
            elif kind == "CompleteEvent":
                state.complete = True
                state.last_seen_slot = event_slot

        for mark in msg.get("marks") or []:
            if not isinstance(mark, dict):
                continue
            name = mark.get("mint")
            if not name:
                continue
            state = self.mint(name, slot)
            state.set_reserves(mark, as_int(mark.get("slot"), slot))

        account = msg.get("account") or {}
        self.cash = as_int(account.get("cash_lamports"), self.cash)
        new_positions = {}
        for pos in account.get("positions") or []:
            if not isinstance(pos, dict) or not pos.get("mint"):
                continue
            tokens = as_int(pos.get("token_amount"))
            if tokens > 0:
                new_positions[pos["mint"]] = (
                    tokens, as_int(pos.get("cost_lamports")))
        # Round-trip bookkeeping: a held mint that has fully exited.
        for name, (_tokens, cost) in self.prev_positions.items():
            if name not in new_positions:
                state = self.mints.get(name)
                if cost >= MIN_ORDER:
                    self.round_trips += 1
                if state is not None:
                    state.last_exit_slot = slot
                    price = state.price()
                    if price is not None:
                        state.last_exit_price = price
                    state.reset_holding_flags()
        for name in new_positions:
            state = self.mint(name, slot)
            if name not in self.prev_positions:
                state.holding_since = slot
                state.peak_since_entry = state.price()
        self.positions = new_positions
        self.prev_positions = dict(new_positions)

        equity = float(self.cash)
        for name, (tokens, _cost) in self.positions.items():
            state = self.mints.get(name)
            price = state.price() if state is not None else None
            if price is not None:
                equity += tokens * price
                if state.peak_since_entry is None or price > state.peak_since_entry:
                    state.peak_since_entry = price
        self.equity = equity
        if equity > self.peak_equity:
            self.peak_equity = equity

        if self.last_prune_slot is None or slot - self.last_prune_slot >= 500:
            self.last_prune_slot = slot
            keep = set(self.positions) | self.pending_mints()
            stale = [name for name, state in self.mints.items()
                     if name not in keep and slot - state.last_seen_slot > 8000]
            for name in stale:
                del self.mints[name]
        return slot, touched

    def cap_for(self, state):
        return state.rq * self.max_order_bps // 10000

    def drawdown(self):
        if self.peak_equity <= 0:
            return 0.0
        return max(0.0, 1.0 - self.equity / self.peak_equity)

    def candidates(self, slot, touched):
        relaxed = (
            self.first_slot is not None
            and slot - self.first_slot > 20000
            and self.round_trips < 25
        )
        need_rise_75 = 0.10 if relaxed else 0.15
        need_ratio = 2.0 if relaxed else 2.5
        pending = self.pending_mints()
        found = []
        for name in touched:
            if name in self.positions or name in pending:
                continue
            state = self.mints.get(name)
            if state is None or state.complete:
                continue
            if state.entry_count >= 2:
                continue
            if not (7 * SOL // 10 <= state.rq <= 48 * SOL):
                continue
            if slot - state.created_slot > 6000:
                continue
            price = state.price()
            if price is None or price <= 0 or not state.first_price:
                continue
            if price > 6.0 * state.first_price:
                continue
            if self.cap_for(state) < MIN_ORDER:
                continue
            old75 = state.price_ago(slot, 75)
            old25 = state.price_ago(slot, 25)
            if not old75 or not old25:
                continue
            rise75 = price / old75 - 1.0
            rise25 = price / old25 - 1.0
            if rise75 < need_rise_75 or rise25 < 0.05:
                continue
            buy_vol, sell_vol, trades, buyers, top_share, creator_sold = \
                state.flow_stats(slot, 75)
            if buy_vol < 6 * SOL // 10 or trades < 8 or buyers < 5:
                continue
            if buy_vol < need_ratio * max(sell_vol, 1):
                continue
            if top_share > 0.65 or creator_sold:
                continue
            if state.last_exit_slot is not None:
                if slot - state.last_exit_slot < 150:
                    continue
                if state.last_exit_price and price < 1.10 * state.last_exit_price:
                    continue
            net_inflow = max(buy_vol - sell_vol, 1)
            score = (math.log1p(net_inflow / SOL)
                     + 2.0 * min(rise75, 2.0)
                     + 0.15 * buyers)
            found.append((score, name))
        found.sort(key=lambda item: (-item[0], item[1]))
        return found

    def decide(self, slot, touched):
        orders = []
        ordered_mints = set()
        pending = self.pending_mints()
        dd = self.drawdown()
        cash_reserve = int(0.10 * self.equity)
        spendable = self.free_cash() - cash_reserve

        def add_buy(name, amount):
            nonlocal spendable
            amount = int(amount)
            if amount < MIN_ORDER or amount > spendable:
                return False
            if name in ordered_mints or name in pending:
                return False
            client_id = self.next_id()
            orders.append({
                "side": "buy",
                "client_id": client_id,
                "mint": name,
                "quote_lamports": str(amount),
                "max_slippage_bps": 2000,
            })
            self.pending[client_id] = {
                "mint": name, "side": "buy", "amount": amount, "slot": slot}
            ordered_mints.add(name)
            spendable -= amount + self.tx_fee
            return True

        def add_sell(name, tokens):
            tokens = int(tokens)
            if tokens <= 0 or name in ordered_mints or name in pending:
                return False
            client_id = self.next_id()
            orders.append({
                "side": "sell",
                "client_id": client_id,
                "mint": name,
                "token_amount": str(tokens),
                "max_slippage_bps": 3500,
            })
            self.pending[client_id] = {
                "mint": name, "side": "sell", "amount": 0, "slot": slot}
            ordered_mints.add(name)
            return True

        found = self.candidates(slot, touched)
        committed = set(self.positions) | {
            order["mint"] for order in self.pending.values()
            if order["side"] == "buy"}

        # --- Exits first -------------------------------------------------
        exit_orders = []
        weakest = None  # (gain_ratio, name)
        for name in sorted(self.positions):
            state = self.mints.get(name)
            tokens, cost = self.positions[name]
            if state is None or state.complete or name in pending:
                continue
            price = state.price()
            if price is None or tokens <= 0 or cost <= 0:
                continue
            avg_cost = cost / tokens
            if avg_cost <= 0:
                continue
            ratio = price / avg_cost
            if weakest is None or ratio < weakest[0]:
                weakest = (ratio, name)
            peak = state.peak_since_entry or price
            buy30, sell30, _t, _b, _s, _c = state.flow_stats(slot, 30)
            full_exit = False
            if ratio <= 0.82:
                full_exit = True
            elif peak >= 3.0 * avg_cost and price <= 0.80 * peak:
                full_exit = True
            elif peak >= 1.6 * avg_cost and price <= 0.72 * peak:
                full_exit = True
            elif sell30 > 2 * max(buy30, 1) and price < 0.90 * peak:
                full_exit = True
            elif (state.last_trade_slot is not None
                    and slot - state.last_trade_slot >= 240):
                full_exit = True
            elif (state.holding_since is not None
                    and slot - state.holding_since > 2400 and ratio < 1.2):
                full_exit = True
            if full_exit:
                exit_orders.append((name, tokens))
                continue
            # Partial harvests / take-profits, one per mint per batch.
            partial = None
            if not state.harvest1_done and state.rq >= 50 * SOL:
                partial = (tokens * 40 // 100, "harvest1_done")
            elif not state.harvest2_done and state.rq >= 68 * SOL:
                partial = (tokens * 40 // 100, "harvest2_done")
            elif not state.tp1_done and ratio >= 2.2:
                partial = (tokens // 4, "tp1_done")
            elif not state.tp2_done and ratio >= 3.5:
                partial = (tokens // 4, "tp2_done")
            if partial is not None and 0 < partial[0] < tokens:
                exit_orders.append((name, partial[0]))
                setattr(state, partial[1], True)

        # Rotation: full book, strong candidate, weak holding.
        if (len(committed) >= self.max_positions and found
                and found[0][0] >= 2.0 and weakest is not None
                and weakest[0] <= 0.92
                and weakest[1] not in [name for name, _ in exit_orders]):
            name = weakest[1]
            exit_orders.append((name, self.positions[name][0]))

        for name, tokens in exit_orders:
            add_sell(name, tokens)
        exit_count = len(orders)

        # --- Pyramid adds ------------------------------------------------
        for name in sorted(self.positions):
            if len(orders) >= self.max_orders:
                break
            if name in ordered_mints or name in pending:
                continue
            state = self.mints.get(name)
            tokens, cost = self.positions[name]
            if state is None or state.complete or tokens <= 0 or cost <= 0:
                continue
            price = state.price()
            if price is None:
                continue
            avg_cost = cost / tokens
            if avg_cost <= 0 or price < 1.03 * avg_cost:
                continue
            peak = state.peak_since_entry or price
            if price < 0.92 * peak:
                continue
            buy30, sell30, _t, _b, _s, _c = state.flow_stats(slot, 30)
            if buy30 <= sell30:
                continue
            gain = price / avg_cost - 1.0
            if gain > 0.50 and state.rq > 25 * SOL:
                target = int(0.35 * self.equity)
            else:
                target = int(0.18 * self.equity)
            room = target - cost
            if room < MIN_ORDER:
                continue
            amount = min(self.cap_for(state), room, spendable)
            if dd > 0.30:
                amount = amount // 2
            if amount >= MIN_ORDER:
                add_buy(name, amount)

        # --- New entries -------------------------------------------------
        slots_free = self.max_positions - len(committed)
        entries = 0
        for _score, name in found:
            if entries >= 2 or slots_free <= 0:
                break
            if len(orders) >= self.max_orders:
                break
            state = self.mints[name]
            probe = max(12 * SOL // 100, int(0.025 * self.equity))
            if dd > 0.42:
                probe = min(probe, 3 * SOL // 100)
            elif dd > 0.30:
                probe = max(MIN_ORDER, probe // 2)
            amount = min(self.cap_for(state), probe, spendable)
            if amount < MIN_ORDER:
                continue
            if add_buy(name, amount):
                state.entry_count += 1
                entries += 1
                slots_free -= 1

        # Exits, then adds, then entries: construction order already does
        # this; exit_count is kept for clarity in case of future reordering.
        _ = exit_count
        return orders[:self.max_orders]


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
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        if kind == "hello":
            try:
                bot.handle_hello(msg)
            except Exception:
                pass
        elif kind == "batch":
            seq = msg.get("seq")
            orders = []
            try:
                slot, touched = bot.update_state(msg)
            except Exception:
                slot, touched = as_int(msg.get("slot")), set()
            try:
                orders = bot.decide(slot, touched)
            except Exception:
                orders = []
            reply = {"type": "reply", "seq": seq, "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
