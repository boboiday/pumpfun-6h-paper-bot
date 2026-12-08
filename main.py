#!/usr/bin/env python3
"""Deterministic Pump.fun 6h paper-trading bot.

Protocol: hello -> no reply; batch -> exactly one reply echoing seq;
done -> no reply and exit. All u64 quantities arrive as decimal strings.
Strategy: small momentum probes on young, actively traded coins, adds
only into proven winners, and disciplined trailing/stale exits.
"""
import json
import sys

SOL = 1_000_000_000
MIN_ORDER = SOL // 100  # 0.01 SOL


def as_int(value, default=0):
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def first_int(obj, keys, default=0):
    if not isinstance(obj, dict):
        return default
    for key in keys:
        if key in obj and obj[key] is not None:
            return as_int(obj[key], default)
    return default


def nested(obj, keys):
    if not isinstance(obj, dict):
        return {}
    for key in keys:
        val = obj.get(key)
        if isinstance(val, dict):
            return val
    return {}


class Bot:
    def __init__(self):
        self.caps = {}
        self.capital = 10 * SOL
        self.fees = {}
        self.cash = self.capital
        self.positions = {}       # mint -> [token_amount, cost_lamports]
        self.pending = {}         # mint -> order dict
        self.pending_by_id = {}   # client_id -> mint
        self.created = {}         # mint -> first slot seen
        self.trades = {}          # mint -> trade count
        self.last_trade = {}      # mint -> slot
        self.flow = {}            # mint -> list of [slot, buy_quote, sell_quote]
        self.vq = {}              # mint -> virtual quote reserves
        self.vt = {}              # mint -> virtual token reserves
        self.rq = {}              # mint -> real quote reserves
        self.completed = set()
        self.entered = set()
        self.peak_price = {}      # mint -> best price seen while held
        self.last_buy_slot = {}
        self.first_held_slot = {}
        self.partials_done = {}   # mint -> set of thresholds taken
        self.harvest_done = {}    # mint -> set of rq thresholds taken
        self.peak_equity = 0
        self.counter = 0
        self.slot = 0

    # ---------- state ingestion ----------
    def on_hello(self, msg):
        caps = msg.get("caps")
        if isinstance(caps, dict):
            self.caps = caps
        capital = msg.get("capital")
        if isinstance(capital, dict):
            self.capital = first_int(capital, ("lamports", "amount", "cash"), self.capital)
        elif capital is not None:
            self.capital = as_int(capital, self.capital)
        fees = msg.get("fees")
        if isinstance(fees, dict):
            self.fees = fees
        self.cash = self.capital
        self.peak_equity = max(self.peak_equity, self.capital)

    def price(self, mint):
        vt = self.vt.get(mint, 0)
        vq = self.vq.get(mint, 0)
        if vt <= 0 or vq <= 0:
            return 0.0
        return vq / vt

    def note_reserves(self, mint, obj):
        if not mint or not isinstance(obj, dict):
            return
        src = obj
        reserves = nested(obj, ("reserves", "curve", "bonding_curve"))
        if reserves:
            merged = dict(reserves)
            merged.update(obj)
            src = merged
        vq = first_int(src, ("virtual_quote_reserves", "vq", "virtual_quote", "quote_reserves"))
        vt = first_int(src, ("virtual_token_reserves", "vt", "virtual_token", "token_reserves"))
        rq = first_int(src, ("real_quote_reserves", "rq", "real_quote"))
        if vq > 0:
            self.vq[mint] = vq
        if vt > 0:
            self.vt[mint] = vt
        if rq > 0:
            self.rq[mint] = rq
        elif vq > 0 and mint not in self.rq:
            # Fall back to virtual quote only when no real figure exists.
            self.rq[mint] = vq

    def on_event(self, ev, touched):
        if not isinstance(ev, dict):
            return
        kind = ev.get("event") or ev.get("kind") or ev.get("type") or ""
        mint = ev.get("mint") or ev.get("token") or ev.get("address")
        if not mint:
            return
        mint = str(mint)
        touched.add(mint)
        slot = first_int(ev, ("slot",), self.slot)
        if mint not in self.created:
            self.created[mint] = slot
        self.note_reserves(mint, ev)
        if kind == "Create":
            self.created[mint] = slot
        elif kind == "Trade":
            self.trades[mint] = self.trades.get(mint, 0) + 1
            self.last_trade[mint] = slot
            quote = first_int(ev, ("quote_amount", "quote_lamports", "sol_amount", "amount"))
            side = str(ev.get("side") or "").lower()
            is_buy = ev.get("is_buy")
            if is_buy is None:
                is_buy = side in ("buy", "b")
            flow = self.flow.setdefault(mint, [])
            flow.append([slot, quote if is_buy else 0, 0 if is_buy else quote])
            cutoff = self.slot - 60
            self.flow[mint] = [f for f in flow if f[0] >= cutoff]
        elif kind == "Complete":
            self.completed.add(mint)

    def on_mark(self, mark, touched):
        if not isinstance(mark, dict):
            return
        mint = mark.get("mint") or mark.get("token") or mark.get("address")
        if not mint:
            return
        mint = str(mint)
        touched.add(mint)
        if mint not in self.created:
            self.created[mint] = self.slot
        self.note_reserves(mint, mark)

    def on_fill(self, fill):
        if not isinstance(fill, dict):
            return
        client_id = fill.get("client_id") or fill.get("id")
        mint = fill.get("mint") or fill.get("token")
        if client_id is not None and str(client_id) in self.pending_by_id:
            mint = self.pending_by_id.pop(str(client_id))
        if not mint:
            return
        mint = str(mint)
        order = self.pending.pop(mint, None)
        if order is not None:
            self.pending_by_id.pop(str(order.get("client_id")), None)
        side = str(fill.get("side") or (order or {}).get("side") or "").lower()
        quote = first_int(fill, ("quote_amount", "quote_lamports", "cost_lamports", "amount"))
        tokens = first_int(fill, ("token_amount", "tokens", "amount_tokens"))
        if side == "buy" and tokens > 0:
            pos = self.positions.get(mint, [0, 0])
            pos[0] += tokens
            pos[1] += quote
            self.positions[mint] = pos
            self.cash -= quote
        elif side == "sell" and tokens > 0:
            pos = self.positions.get(mint, [0, 0])
            if pos[0] > 0:
                keep = max(0, pos[0] - tokens)
                pos[1] = pos[1] * keep // pos[0] if keep else 0
                pos[0] = keep
            if pos[0] <= 0:
                self.positions.pop(mint, None)
            else:
                self.positions[mint] = pos
            self.cash += quote

    def on_portfolio(self, msg):
        portfolio = nested(msg, ("portfolio", "state", "account"))
        src = portfolio if portfolio else msg
        cash = None
        if isinstance(src.get("cash"), dict):
            cash = first_int(src["cash"], ("lamports", "amount"), -1)
        elif "cash" in src:
            cash = as_int(src.get("cash"), -1)
        elif "cash_lamports" in src:
            cash = as_int(src.get("cash_lamports"), -1)
        elif "lamports" in src and portfolio:
            cash = as_int(src.get("lamports"), -1)
        if cash is not None and cash >= 0:
            self.cash = cash
        positions = src.get("positions")
        if isinstance(positions, dict):
            positions = [dict(v, mint=k) if isinstance(v, dict) else {"mint": k}
                         for k, v in positions.items()]
        if isinstance(positions, list):
            fresh = {}
            for pos in positions:
                if not isinstance(pos, dict):
                    continue
                mint = pos.get("mint") or pos.get("token")
                if not mint:
                    continue
                tokens = first_int(pos, ("token_amount", "tokens", "amount"))
                cost = first_int(pos, ("cost_lamports", "cost", "quote_amount"))
                if tokens > 0:
                    fresh[str(mint)] = [tokens, cost]
            self.positions = fresh

    # ---------- valuation ----------
    def equity(self):
        total = self.cash
        for mint, (tokens, _cost) in self.positions.items():
            total += int(tokens * self.price(mint))
        return total

    def pending_buy_total(self):
        total = 0
        for order in self.pending.values():
            if order.get("side") == "buy":
                total += as_int(order.get("quote_lamports"))
        return total

    def max_buy(self, mint):
        return self.rq.get(mint, 0) * 100 // 10000

    # ---------- order helpers ----------
    def next_id(self):
        self.counter += 1
        return "b%d" % self.counter

    def add_buy(self, orders, mint, size, slippage):
        if mint in self.pending or size < MIN_ORDER or len(orders) >= 16:
            return False
        order = {
            "side": "buy",
            "client_id": self.next_id(),
            "mint": mint,
            "quote_lamports": str(int(size)),
            "max_slippage_bps": slippage,
        }
        orders.append(order)
        self.pending[mint] = order
        self.pending_by_id[order["client_id"]] = mint
        self.entered.add(mint)
        self.last_buy_slot[mint] = self.slot
        return True

    def add_sell(self, orders, mint, tokens, slippage):
        if mint in self.pending or tokens <= 0 or len(orders) >= 16:
            return False
        order = {
            "side": "sell",
            "client_id": self.next_id(),
            "mint": mint,
            "token_amount": str(int(tokens)),
            "max_slippage_bps": slippage,
        }
        orders.append(order)
        self.pending[mint] = order
        self.pending_by_id[order["client_id"]] = mint
        return True

    # ---------- strategy ----------
    def decide(self, touched):
        orders = []
        equity = self.equity()
        if equity > self.peak_equity:
            self.peak_equity = equity
        drawdown = 0.0
        if self.peak_equity > 0:
            drawdown = 1.0 - equity / self.peak_equity
        free_cash = self.cash - self.pending_buy_total()
        spendable = free_cash - equity * 20 // 100

        held = sorted(self.positions.keys())
        for mint in held:
            if mint not in self.first_held_slot:
                self.first_held_slot[mint] = self.slot
            p = self.price(mint)
            if p > self.peak_price.get(mint, 0.0):
                self.peak_price[mint] = p

        # Risk off before risk on: exits are decided ahead of any new buy.
        for mint in held:
            if len(orders) >= 16:
                break
            if mint in self.pending:
                continue
            tokens, cost = self.positions[mint]
            p = self.price(mint)
            if tokens <= 0 or p <= 0 or cost <= 0:
                continue
            avg = cost / tokens
            peak = self.peak_price.get(mint, p)
            held_slots = self.slot - self.first_held_slot.get(mint, self.slot)
            stale = self.slot - self.last_trade.get(mint, self.first_held_slot.get(mint, self.slot)) >= 240
            full = (
                p <= 0.80 * avg
                or (peak >= 1.4 * avg and p <= 0.85 * peak)
                or stale
                or (held_slots > 1500 and p < 1.10 * avg)
                or mint in self.completed
            )
            if full:
                self.add_sell(orders, mint, tokens, 3500)
                continue
            taken = self.partials_done.setdefault(mint, set())
            partial = False
            for threshold in (3.0, 1.8):
                if p >= threshold * avg and threshold not in taken:
                    if self.add_sell(orders, mint, max(1, tokens * 30 // 100), 3500):
                        taken.add(threshold)
                        partial = True
                    break
            if partial:
                continue
            harvested = self.harvest_done.setdefault(mint, set())
            for rq_level in (68, 50):
                if self.rq.get(mint, 0) >= rq_level * SOL and rq_level not in harvested:
                    if self.add_sell(orders, mint, max(1, tokens * 40 // 100), 3500):
                        harvested.add(rq_level)
                    break

        # Adds: only into proven winners still near their peak.
        for mint in held:
            if len(orders) >= 16 or spendable < MIN_ORDER:
                break
            if mint in self.pending:
                continue
            tokens, cost = self.positions[mint]
            p = self.price(mint)
            if tokens <= 0 or p <= 0 or cost <= 0:
                continue
            avg = cost / tokens
            gain = p / avg
            if self.slot - self.last_buy_slot.get(mint, -10 ** 9) < 25:
                continue
            if gain < 1.5:
                continue
            if drawdown > 0.35 and gain <= 2.0:
                continue
            peak = self.peak_price.get(mint, p)
            if peak > 0 and p < 0.95 * peak:
                continue
            buy_flow = sum(f[1] for f in self.flow.get(mint, []) if f[0] >= self.slot - 30)
            sell_flow = sum(f[2] for f in self.flow.get(mint, []) if f[0] >= self.slot - 30)
            if buy_flow <= sell_flow:
                continue
            target_pct = 35 if (gain > 2.0 and self.rq.get(mint, 0) > 25 * SOL) else 15
            room = equity * target_pct // 100 - int(tokens * p)
            size = min(self.max_buy(mint), equity * 3 // 100, room, spendable)
            if equity < 7 * SOL:
                size //= 2
            if size < MIN_ORDER:
                continue
            if self.add_buy(orders, mint, size, 2000):
                spendable -= size

        # Entries: at most two fresh probes per batch, five committed mints.
        committed = set(self.positions.keys())
        for mint, order in self.pending.items():
            if order.get("side") == "buy":
                committed.add(mint)
        candidates = []
        for mint in touched:
            if mint in self.entered or mint in self.positions or mint in self.pending:
                continue
            if mint in self.completed:
                continue
            if self.slot - self.created.get(mint, self.slot) > 200:
                continue
            rq = self.rq.get(mint, 0)
            if rq < SOL or rq > 8 * SOL:
                continue
            if self.trades.get(mint, 0) < 3:
                continue
            if self.max_buy(mint) < MIN_ORDER:
                continue
            candidates.append(mint)
        candidates.sort(key=lambda m: (-self.rq.get(m, 0), m))
        placed = 0
        for mint in candidates:
            if placed >= 2 or len(orders) >= 16 or len(committed) >= 5:
                break
            if spendable < MIN_ORDER:
                break
            size = min(self.max_buy(mint), SOL * 2 // 100, equity * 4 // 1000, spendable)
            if size < MIN_ORDER:
                continue
            if self.add_buy(orders, mint, size, 2000):
                spendable -= size
                committed.add(mint)
                placed += 1
        return orders

    def prune(self):
        if len(self.created) <= 8000:
            return
        keep = set(self.positions.keys()) | set(self.pending.keys())
        ranked = sorted(self.created.items(), key=lambda kv: (kv[1], kv[0]))
        for mint, _slot in ranked:
            if len(self.created) <= 8000:
                break
            if mint in keep:
                continue
            for store in (self.created, self.trades, self.last_trade, self.flow,
                          self.vq, self.vt, self.rq, self.peak_price,
                          self.last_buy_slot, self.first_held_slot,
                          self.partials_done, self.harvest_done):
                store.pop(mint, None)
            self.completed.discard(mint)

    def on_batch(self, msg):
        seq = msg.get("seq")
        try:
            self.slot = first_int(msg, ("slot",), self.slot)
            touched = set()
            events = msg.get("events")
            if isinstance(events, list):
                for ev in events:
                    self.on_event(ev, touched)
            marks = msg.get("marks")
            if isinstance(marks, dict):
                marks = [dict(v, mint=k) if isinstance(v, dict) else {"mint": k}
                         for k, v in marks.items()]
            if isinstance(marks, list):
                for mark in marks:
                    self.on_mark(mark, touched)
            fills = msg.get("fills")
            if isinstance(fills, list):
                for fill in fills:
                    self.on_fill(fill)
            self.on_portfolio(msg)
            orders = self.decide(touched)
            self.prune()
        except Exception:
            orders = []
        return {"type": "reply", "seq": seq, "orders": orders}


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
            # No reply to hello: replying would shift every later seq.
            continue
        if kind == "done":
            return
        if kind == "batch":
            reply = bot.on_batch(msg)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()


if __name__ == "__main__":
    main()
