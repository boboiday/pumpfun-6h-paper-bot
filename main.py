#!/usr/bin/env python3
"""Early-probe plus pyramid paper bot for agent-fun/replay/v2.

Newborn coins get a tiny probe while they are still young and liquid
enough to exit. Size is only added to positions that have already
moved well above cost and are still near their peak; losers are cut
fast and winners are trimmed in stages. Fully deterministic.
"""
import json
import sys
from collections import deque

SOL = 1_000_000_000
MIN_TRADE = SOL // 100  # 0.01 SOL


def to_int(value, default=0):
    try:
        if value is None:
            return default
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            return value
        return int(str(value).strip())
    except (ValueError, TypeError):
        try:
            return int(float(str(value)))
        except (ValueError, TypeError):
            return default


class MintState:
    __slots__ = (
        "mint", "created_slot", "creator", "vq", "vt", "real_q", "real_t",
        "complete", "first_price", "peak_price", "last_trade_slot",
        "flow", "trades", "entered", "entry_slot", "partial_18",
        "partial_30", "harvest_50", "harvest_68", "peak_since_entry",
        "holding_since", "last_add_slot",
    )

    def __init__(self, mint):
        self.mint = mint
        self.created_slot = None
        self.creator = None
        self.vq = 0
        self.vt = 0
        self.real_q = 0
        self.real_t = 0
        self.complete = False
        self.first_price = None
        self.peak_price = None
        self.last_trade_slot = None
        self.flow = deque()
        self.trades = 0
        self.entered = False
        self.entry_slot = None
        self.partial_18 = False
        self.partial_30 = False
        self.harvest_50 = False
        self.harvest_68 = False
        self.peak_since_entry = None
        self.holding_since = None
        self.last_add_slot = None

    def price(self):
        if self.vq > 0 and self.vt > 0:
            return (self.vq, self.vt)
        return None

    def note_price(self, held):
        p = self.price()
        if p is None:
            return
        if self.first_price is None:
            self.first_price = p
        if self.peak_price is None or p[0] * self.peak_price[1] > self.peak_price[0] * p[1]:
            self.peak_price = p
        if held or self.entered:
            if (self.peak_since_entry is None
                    or p[0] * self.peak_since_entry[1] > self.peak_since_entry[0] * p[1]):
                self.peak_since_entry = p

    def update_reserves(self, src, held):
        if "virtual_quote_reserves" in src:
            self.vq = to_int(src.get("virtual_quote_reserves"), self.vq)
        if "virtual_token_reserves" in src:
            self.vt = to_int(src.get("virtual_token_reserves"), self.vt)
        if "real_quote_reserves" in src:
            self.real_q = to_int(src.get("real_quote_reserves"), self.real_q)
        if "real_token_reserves" in src:
            self.real_t = to_int(src.get("real_token_reserves"), self.real_t)
        self.note_price(held)


def price_vs_avg(state, token_amount, cost, num, den):
    """Return -1/0/1 comparing price with (num/den) * average cost."""
    p = state.price()
    if p is None or token_amount <= 0 or cost <= 0:
        return None
    left = den * p[0] * token_amount
    right = num * cost * p[1]
    if left < right:
        return -1
    if left > right:
        return 1
    return 0


def price_vs_peak(state, num, den):
    p = state.price()
    peak = state.peak_since_entry
    if p is None or peak is None:
        return None
    left = den * p[0] * peak[1]
    right = num * peak[0] * p[1]
    if left < right:
        return -1
    if left > right:
        return 1
    return 0


class Bot:
    def __init__(self):
        self.states = {}
        self.pending = {}  # client_id -> dict(mint, side, amount, full_exit, cost)
        self.counted_exits = set()
        self.next_id = 1
        self.cash = 0
        self.positions = {}  # mint -> (token_amount, cost_lamports)
        self.capital = 10 * SOL
        self.max_open = 5
        self.max_order_bps = 100
        self.max_orders = 16
        self.tx_fee = 10_000
        self.peak_equity = 0
        self.round_trips = 0
        self.slot = 0

    def state(self, mint):
        st = self.states.get(mint)
        if st is None:
            st = MintState(mint)
            self.states[mint] = st
        return st

    def pending_mints(self):
        return {p["mint"] for p in self.pending.values()}

    def on_hello(self, msg):
        cap = msg.get("capital") or {}
        if isinstance(cap, dict):
            self.capital = to_int(cap.get("lamports"), self.capital) or self.capital
        caps = msg.get("caps") or {}
        if isinstance(caps, dict):
            self.max_open = to_int(caps.get("max_open_positions"), self.max_open) or self.max_open
            self.max_order_bps = to_int(
                caps.get("max_order_bps_of_real_reserve"), self.max_order_bps) or self.max_order_bps
            self.max_orders = to_int(caps.get("max_orders_per_batch"), self.max_orders) or self.max_orders
        fees = msg.get("fees") or {}
        if isinstance(fees, dict):
            total = sum(to_int(v) for v in fees.values())
            if total > 0:
                self.tx_fee = total
        self.cash = self.capital
        self.peak_equity = self.capital

    def equity(self):
        total = self.cash
        for mint, (token_amount, cost) in self.positions.items():
            st = self.states.get(mint)
            p = st.price() if st is not None else None
            if p is not None and token_amount > 0:
                total += token_amount * p[0] // p[1]
            else:
                total += cost
        return total

    def spendable(self, equity):
        committed = sum(p["amount"] + self.tx_fee
                        for p in self.pending.values() if p["side"] == "buy")
        return self.cash - committed - equity * 20 // 100

    def apply_fills(self, fills):
        if isinstance(fills, dict):
            fills = list(fills.values())
        if not isinstance(fills, list):
            return
        for fill in fills:
            if not isinstance(fill, dict):
                continue
            cid = fill.get("client_id")
            pend = self.pending.pop(cid, None) if cid in self.pending else None
            if pend is None:
                mint = fill.get("mint")
                for key in list(self.pending):
                    if self.pending[key]["mint"] == mint:
                        pend = self.pending.pop(key)
                        cid = key
                        break
            if pend is not None and pend.get("full_exit") and pend.get("cost", 0) >= MIN_TRADE:
                if cid not in self.counted_exits:
                    self.counted_exits.add(cid)
                    self.round_trips += 1

    def apply_account(self, account):
        if not isinstance(account, dict):
            return
        if "cash_lamports" in account:
            self.cash = to_int(account.get("cash_lamports"), self.cash)
        raw = account.get("positions") or []
        new_positions = {}
        if isinstance(raw, dict):
            items = []
            for mint, pos in raw.items():
                if isinstance(pos, dict):
                    merged = dict(pos)
                    merged.setdefault("mint", mint)
                    items.append(merged)
            raw = items
        if isinstance(raw, list):
            for pos in raw:
                if not isinstance(pos, dict):
                    continue
                mint = pos.get("mint")
                if not mint:
                    continue
                token_amount = to_int(pos.get("token_amount"))
                cost = to_int(pos.get("cost_lamports"))
                if token_amount > 0:
                    new_positions[mint] = (token_amount, cost)
        # A held mint vanishing after a full-exit sell completes a round trip.
        for mint in list(self.positions):
            if mint not in new_positions:
                for cid in list(self.pending):
                    pend = self.pending[cid]
                    if pend["mint"] == mint and pend.get("full_exit"):
                        if pend.get("cost", 0) >= MIN_TRADE and cid not in self.counted_exits:
                            self.counted_exits.add(cid)
                            self.round_trips += 1
                        del self.pending[cid]
                st = self.states.get(mint)
                if st is not None:
                    st.holding_since = None
        for mint in new_positions:
            st = self.state(mint)
            if mint not in self.positions or st.holding_since is None:
                if st.holding_since is None:
                    st.holding_since = self.slot
            st.note_price(True)
        self.positions = new_positions

    def apply_events(self, events, touched):
        if not isinstance(events, list):
            return
        for ev in events:
            if not isinstance(ev, dict):
                continue
            mint = ev.get("mint")
            if not mint:
                continue
            touched.add(mint)
            st = self.state(mint)
            kind = ev.get("event") or ev.get("kind") or ev.get("type")
            ev_slot = to_int(ev.get("slot"), self.slot)
            held = mint in self.positions
            if kind == "CreateEvent":
                st.created_slot = ev_slot
                st.creator = ev.get("creator")
                st.real_q = 0
                st.update_reserves(ev, held)
                if st.last_trade_slot is None:
                    st.last_trade_slot = ev_slot
            elif kind == "TradeEvent":
                if ev.get("creator") is not None:
                    st.creator = ev.get("creator")
                st.update_reserves(ev, held)
                st.last_trade_slot = ev_slot
                st.trades += 1
                st.flow.append((ev_slot, bool(ev.get("is_buy")),
                                to_int(ev.get("quote_amount"))))
                while st.flow and st.flow[0][0] < self.slot - 200:
                    st.flow.popleft()
            elif kind == "CompleteEvent":
                st.complete = True
            else:
                st.update_reserves(ev, held)

    def apply_marks(self, marks, touched):
        if isinstance(marks, dict):
            items = []
            for mint, mark in marks.items():
                if isinstance(mark, dict):
                    merged = dict(mark)
                    merged.setdefault("mint", mint)
                    items.append(merged)
            marks = items
        if not isinstance(marks, list):
            return
        for mark in marks:
            if not isinstance(mark, dict):
                continue
            mint = mark.get("mint")
            if not mint:
                continue
            touched.add(mint)
            self.state(mint).update_reserves(mark, mint in self.positions)

    def prune(self):
        for mint in list(self.states):
            if mint in self.positions or mint in self.pending_mints():
                continue
            st = self.states[mint]
            last = st.last_trade_slot
            if last is None:
                last = st.created_slot
            if last is not None and self.slot - last > 8000:
                del self.states[mint]

    def decide(self, touched):
        orders = []
        equity = self.equity()
        if equity > self.peak_equity:
            self.peak_equity = equity
        drawdown_over_35 = (
            self.peak_equity > 0 and equity * 100 < self.peak_equity * 65)

        def room():
            return len(orders) < self.max_orders

        def issue_buy(st, amount):
            cid = "o%d" % self.next_id
            self.next_id += 1
            orders.append({
                "side": "buy",
                "client_id": cid,
                "mint": st.mint,
                "quote_lamports": str(amount),
                "max_slippage_bps": 2000,
            })
            self.pending[cid] = {"mint": st.mint, "side": "buy",
                                 "amount": amount, "full_exit": False, "cost": 0}

        def issue_sell(st, token_amount, full_exit, cost):
            cid = "o%d" % self.next_id
            self.next_id += 1
            orders.append({
                "side": "sell",
                "client_id": cid,
                "mint": st.mint,
                "token_amount": str(token_amount),
                "max_slippage_bps": 3500,
            })
            self.pending[cid] = {"mint": st.mint, "side": "sell",
                                 "amount": 0, "full_exit": full_exit, "cost": cost}

        def cap_for(st):
            return st.real_q * self.max_order_bps // 10000

        # 1) Exits on holdings.
        for mint in sorted(self.positions):
            if not room():
                break
            if mint in self.pending_mints():
                continue
            st = self.states.get(mint)
            if st is None or st.complete:
                continue
            token_amount, cost = self.positions[mint]
            if token_amount <= 0:
                continue
            st.note_price(True)
            full = False
            cmp80 = price_vs_avg(st, token_amount, cost, 80, 100)
            if cmp80 is not None and cmp80 <= 0:
                full = True
            if not full and st.peak_since_entry is not None:
                peak = st.peak_since_entry
                peak_vs_avg = None
                if cost > 0:
                    left = 100 * peak[0] * token_amount
                    right = 140 * cost * peak[1]
                    peak_vs_avg = (left > right) - (left < right)
                cmp_peak = price_vs_peak(st, 85, 100)
                if peak_vs_avg is not None and peak_vs_avg >= 0 \
                        and cmp_peak is not None and cmp_peak <= 0:
                    full = True
            if not full and st.last_trade_slot is not None \
                    and self.slot - st.last_trade_slot >= 240:
                full = True
            if not full and st.holding_since is not None \
                    and self.slot - st.holding_since > 1500:
                cmp110 = price_vs_avg(st, token_amount, cost, 110, 100)
                if cmp110 is not None and cmp110 < 0:
                    full = True
            if full:
                issue_sell(st, token_amount, True, cost)
                continue
            # Harvest near graduation before staged profit trims.
            if st.real_q >= 50 * SOL and not st.harvest_50:
                amount = token_amount * 40 // 100
                if amount > 0:
                    st.harvest_50 = True
                    issue_sell(st, amount, False, cost)
                    continue
            if st.real_q >= 68 * SOL and st.harvest_50 and not st.harvest_68:
                amount = token_amount * 40 // 100
                if amount > 0:
                    st.harvest_68 = True
                    issue_sell(st, amount, False, cost)
                    continue
            cmp300 = price_vs_avg(st, token_amount, cost, 300, 100)
            if cmp300 is not None and cmp300 >= 0 and not st.partial_30:
                amount = token_amount * 30 // 100
                if amount > 0:
                    st.partial_30 = True
                    issue_sell(st, amount, False, cost)
                    continue
            cmp180 = price_vs_avg(st, token_amount, cost, 180, 100)
            if cmp180 is not None and cmp180 >= 0 and not st.partial_18:
                amount = token_amount * 30 // 100
                if amount > 0:
                    st.partial_18 = True
                    issue_sell(st, amount, False, cost)
                    continue

        # 2) Pyramid adds to proven winners only.
        for mint in sorted(self.positions):
            if not room():
                break
            if mint in self.pending_mints():
                continue
            st = self.states.get(mint)
            if st is None or st.complete:
                continue
            token_amount, cost = self.positions[mint]
            anchor = st.last_add_slot
            if anchor is None:
                anchor = st.holding_since
            if anchor is None or self.slot - anchor < 25:
                continue
            cmp150 = price_vs_avg(st, token_amount, cost, 150, 100)
            if cmp150 is None or cmp150 < 0:
                continue
            cmp_peak = price_vs_peak(st, 95, 100)
            if cmp_peak is None or cmp_peak < 0:
                continue
            buy_vol = 0
            sell_vol = 0
            for flow_slot, is_buy, quote in st.flow:
                if flow_slot >= self.slot - 30:
                    if is_buy:
                        buy_vol += quote
                    else:
                        sell_vol += quote
            if buy_vol <= sell_vol:
                continue
            cmp200 = price_vs_avg(st, token_amount, cost, 200, 100)
            gain_over_100 = cmp200 is not None and cmp200 > 0
            if drawdown_over_35 and not gain_over_100:
                continue
            if gain_over_100 and st.real_q > 25 * SOL:
                target = equity * 35 // 100
            else:
                target = equity * 15 // 100
            if cost >= target:
                continue
            amount = min(cap_for(st), equity * 3 // 100, target - cost,
                         self.spendable(equity) - self.tx_fee)
            if equity < 7 * SOL:
                amount //= 2
            if amount < MIN_TRADE:
                continue
            st.last_add_slot = self.slot
            issue_buy(st, amount)

        # 3) Early tiny probes on newborn coins, breadth first.
        committed = len(set(self.positions)
                        | {p["mint"] for p in self.pending.values()
                           if p["side"] == "buy"})
        slots = min(2, self.max_open - committed, self.max_orders - len(orders))
        if slots > 0:
            candidates = []
            for mint in touched:
                if mint in self.positions or mint in self.pending_mints():
                    continue
                st = self.states.get(mint)
                if st is None or st.complete or st.entered:
                    continue
                if st.created_slot is None or not 0 <= self.slot - st.created_slot <= 200:
                    continue
                if st.real_q < 1 * SOL or st.real_q > 8 * SOL:
                    continue
                if st.trades < 3:
                    continue
                if cap_for(st) < MIN_TRADE:
                    continue
                candidates.append(st)
            candidates.sort(key=lambda s: (-s.real_q, s.mint))
            for st in candidates[:slots]:
                cap = cap_for(st)
                budget = self.spendable(equity) - self.tx_fee
                amount = min(cap, 2 * SOL // 100, equity * 4 // 1000, budget)
                if amount < MIN_TRADE and cap >= MIN_TRADE and budget >= MIN_TRADE:
                    amount = MIN_TRADE
                if amount < MIN_TRADE:
                    continue
                st.entered = True
                st.entry_slot = self.slot
                st.peak_since_entry = st.price()
                issue_buy(st, amount)

        return orders

    def on_batch(self, msg):
        self.slot = to_int(msg.get("slot"), self.slot)
        touched = set()
        self.apply_fills(msg.get("fills"))
        self.apply_events(msg.get("events"), touched)
        self.apply_marks(msg.get("marks"), touched)
        self.apply_account(msg.get("account"))
        orders = self.decide(touched)
        self.prune()
        return orders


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
                bot.on_hello(msg)
            except Exception:
                pass
        elif kind == "done":
            break
        elif kind == "batch":
            seq = msg.get("seq")
            try:
                orders = bot.on_batch(msg)
            except Exception:
                orders = []
            reply = {"type": "reply", "seq": seq, "orders": orders, "flush": False}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()


if __name__ == "__main__":
    main()
