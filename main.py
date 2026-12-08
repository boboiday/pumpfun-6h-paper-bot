#!/usr/bin/env python3
"""Paper-trading bot for the Pump.fun replay: probe young coins, scale into
proven winners, exit mechanically. Standard library only, fully deterministic."""
import json
import sys

SOL = 1_000_000_000
MIN_ORDER = 10_000_000  # 0.01 SOL


def num(d, names, default=None):
    if not isinstance(d, dict):
        return default
    for n in names:
        v = d.get(n)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return v
    return default


def text(d, names, default=None):
    if not isinstance(d, dict):
        return default
    for n in names:
        v = d.get(n)
        if isinstance(v, str) and v:
            return v
    return default


class Mint:
    __slots__ = ("mint", "created", "last_seen", "last_trade", "vq", "vt",
                 "rq", "rt", "trades", "trade_count", "peak", "entry_slot",
                 "last_add", "tokens", "cost", "p18", "p30", "h50", "h68")

    def __init__(self, mint, slot):
        self.mint = mint
        self.created = slot
        self.last_seen = slot
        self.last_trade = slot
        self.vq = self.vt = self.rq = self.rt = 0
        self.trades = []
        self.trade_count = 0
        self.peak = 0.0
        self.entry_slot = None
        self.last_add = None
        self.tokens = 0
        self.cost = 0
        self.p18 = self.p30 = self.h50 = self.h68 = False

    def price(self):
        return self.vq / self.vt if self.vq > 0 and self.vt > 0 else 0.0

    def avg(self):
        return self.cost / self.tokens if self.tokens > 0 and self.cost > 0 else 0.0


class Bot:
    def __init__(self):
        self.mints = {}
        self.ever = set()
        self.pending = {}  # mint -> order dict
        self.cash = 10 * SOL
        self.capital = 10 * SOL
        self.peak_equity = float(10 * SOL)
        self.counter = 0
        self.slot = 0

    def get(self, mint, slot):
        m = self.mints.get(mint)
        if m is None:
            m = Mint(mint, slot)
            self.mints[mint] = m
        return m

    def update_reserves(self, m, d):
        vq = num(d, ("virtual_quote", "virtual_quote_reserves", "vq"))
        vt = num(d, ("virtual_token", "virtual_token_reserves", "vt"))
        rq = num(d, ("real_quote", "real_quote_reserves", "rq"))
        rt = num(d, ("real_token", "real_token_reserves", "rt"))
        if vq is not None:
            m.vq = vq
        if vt is not None:
            m.vt = vt
        if rq is not None:
            m.rq = rq
        if rt is not None:
            m.rt = rt
        p = m.price()
        if m.tokens > 0 and p > m.peak:
            m.peak = p

    def on_hello(self, msg):
        cap = msg.get("capital")
        if isinstance(cap, dict):
            v = num(cap, ("lamports", "amount", "balance"))
            if v:
                self.capital = int(v)
                self.cash = int(v)
                self.peak_equity = float(v)
        elif isinstance(cap, (int, float)):
            self.capital = int(cap)
            self.cash = int(cap)
            self.peak_equity = float(cap)

    def on_fill(self, f):
        if not isinstance(f, dict):
            return
        mint = text(f, ("mint", "token", "address"))
        cid = text(f, ("client_id", "clientId", "id"))
        order = None
        if mint and mint in self.pending:
            order = self.pending.pop(mint)
        elif cid:
            for k, o in list(self.pending.items()):
                if o.get("client_id") == cid:
                    mint = k
                    order = self.pending.pop(k)
                    break
        if not mint:
            return
        status = str(f.get("status", "")).lower()
        if status in ("rejected", "failed", "cancelled", "canceled", "error"):
            return
        side = text(f, ("side", "type")) or (order or {}).get("side")
        m = self.get(mint, self.slot)
        tokens = num(f, ("token_amount", "tokens", "token_quantity", "amount_out", "amount"))
        quote = num(f, ("quote_lamports", "quote_amount", "lamports", "cost", "proceeds", "amount_in"))
        if side == "buy":
            if quote is None and order:
                quote = order.get("quote_lamports", 0)
            if tokens is None:
                p = m.price()
                tokens = int(quote / p) if p > 0 and quote else 0
            tokens = int(tokens or 0)
            quote = int(quote or 0)
            if tokens > 0:
                if m.tokens == 0:
                    m.entry_slot = self.slot
                    m.last_add = self.slot
                    m.peak = m.price()
                    m.p18 = m.p30 = m.h50 = m.h68 = False
                m.tokens += tokens
                m.cost += quote
                self.cash -= quote
                self.ever.add(mint)
        elif side == "sell":
            if tokens is None and order:
                tokens = order.get("token_amount", 0)
            tokens = int(tokens or 0)
            if quote is None:
                quote = int(tokens * m.price())
            quote = int(quote or 0)
            if tokens > 0 and m.tokens > 0:
                sold = min(tokens, m.tokens)
                frac = sold / m.tokens
                m.cost = int(m.cost * (1.0 - frac))
                m.tokens -= sold
                self.cash += quote
                if m.tokens == 0:
                    m.cost = 0
                    m.entry_slot = None
                    m.last_add = None
                    m.peak = 0.0

    def sync_account(self, acct):
        if not isinstance(acct, dict):
            return None
        cash = num(acct, ("cash_lamports", "free_cash_lamports", "balance_lamports",
                          "cash", "free_cash", "balance", "lamports"))
        if cash is not None:
            self.cash = int(cash)
        equity = num(acct, ("equity_lamports", "equity", "net_worth_lamports", "value_lamports"))
        pos = acct.get("positions")
        items = []
        if isinstance(pos, dict):
            for mint, v in pos.items():
                if isinstance(v, dict):
                    d = dict(v)
                    d.setdefault("mint", mint)
                    items.append(d)
                elif isinstance(v, (int, float)):
                    items.append({"mint": mint, "token_amount": v})
        elif isinstance(pos, list):
            items = [p for p in pos if isinstance(p, dict)]
        for p in items:
            mint = text(p, ("mint", "token", "address"))
            if not mint or mint in self.pending:
                continue
            tokens = num(p, ("token_amount", "tokens", "amount", "balance", "quantity"))
            if tokens is None:
                continue
            tokens = int(tokens)
            m = self.get(mint, self.slot)
            if tokens != m.tokens:
                if tokens == 0:
                    m.tokens = 0
                    m.cost = 0
                    m.entry_slot = None
                elif m.tokens > 0:
                    m.cost = int(m.cost * tokens / m.tokens)
                    m.tokens = tokens
                else:
                    cost = num(p, ("cost_lamports", "cost", "cost_basis"))
                    m.tokens = tokens
                    m.cost = int(cost) if cost else int(tokens * m.price())
                    if m.entry_slot is None:
                        m.entry_slot = self.slot
                        m.last_add = self.slot
                        m.peak = m.price()
                    self.ever.add(mint)
        return int(equity) if equity is not None else None

    def equity(self, reported):
        if reported is not None and reported > 0:
            return float(reported)
        total = float(self.cash)
        for m in self.mints.values():
            if m.tokens > 0:
                total += m.tokens * m.price()
        return total

    def make_order(self, side, mint, amount):
        self.counter += 1
        cid = "o%d" % self.counter
        if side == "buy":
            o = {"side": "buy", "client_id": cid, "mint": mint,
                 "quote_lamports": int(amount), "max_slippage_bps": 2000}
        else:
            o = {"side": "sell", "client_id": cid, "mint": mint,
                 "token_amount": int(amount), "max_slippage_bps": 3500}
        self.pending[mint] = o
        return o

    def on_batch(self, msg):
        self.slot = int(num(msg, ("slot",), self.slot) or 0)
        slot = self.slot
        touched = set()
        for ev in msg.get("events") or []:
            if not isinstance(ev, dict):
                continue
            mint = text(ev, ("mint", "token", "address"))
            if not mint:
                continue
            eslot = int(num(ev, ("slot",), slot) or slot)
            m = self.get(mint, eslot)
            kind = ev.get("event") or ev.get("kind") or ""
            if kind == "CreateEvent":
                m.created = eslot
            m.last_seen = max(m.last_seen, eslot)
            self.update_reserves(m, ev)
            if kind == "TradeEvent":
                m.trade_count += 1
                m.last_trade = max(m.last_trade, eslot)
                q = num(ev, ("quote_amount", "quote_lamports", "amount"), 0) or 0
                m.trades.append((eslot, bool(ev.get("is_buy")), float(q)))
                if len(m.trades) > 400:
                    m.trades = m.trades[-400:]
            touched.add(mint)
        for mk in msg.get("marks") or []:
            if not isinstance(mk, dict):
                continue
            mint = text(mk, ("mint", "token", "address"))
            if not mint:
                continue
            m = self.get(mint, slot)
            m.last_seen = max(m.last_seen, slot)
            self.update_reserves(m, mk)
        for f in msg.get("fills") or []:
            self.on_fill(f)
        reported = self.sync_account(msg.get("account"))
        # prune stale unheld state
        for mint in list(self.mints):
            m = self.mints[mint]
            if m.tokens == 0 and mint not in self.pending and slot - m.last_seen > 8000:
                del self.mints[mint]
        eq = self.equity(reported)
        if eq > self.peak_equity:
            self.peak_equity = eq
        dd = (self.peak_equity - eq) / self.peak_equity if self.peak_equity > 0 else 0.0
        pending_buys = sum(o.get("quote_lamports", 0) for o in self.pending.values()
                           if o.get("side") == "buy")
        free_cash = self.cash - pending_buys
        spendable = free_cash - 0.20 * eq
        orders = []

        held = [m for m in self.mints.values() if m.tokens > 0]
        held.sort(key=lambda m: m.mint)
        # exits first
        for m in held:
            if len(orders) >= 16 or m.mint in self.pending:
                continue
            p, avg = m.price(), m.avg()
            if p <= 0 or avg <= 0:
                continue
            if p > m.peak:
                m.peak = p
            full = False
            if p <= 0.80 * avg:
                full = True
            elif m.peak >= 1.4 * avg and p <= 0.85 * m.peak:
                full = True
            elif slot - m.last_trade >= 240:
                full = True
            elif m.entry_slot is not None and slot - m.entry_slot > 1500 and p < 1.10 * avg:
                full = True
            if full:
                orders.append(self.make_order("sell", m.mint, m.tokens))
                continue
            reserve_sol = m.rq / SOL
            frac = None
            if reserve_sol >= 68 and not m.h68:
                frac, m.h68 = 0.40, True
            elif reserve_sol >= 50 and not m.h50:
                frac, m.h50 = 0.40, True
            elif p >= 3.0 * avg and not m.p30:
                frac, m.p30 = 0.30, True
            elif p >= 1.8 * avg and not m.p18:
                frac, m.p18 = 0.30, True
            if frac:
                amt = int(m.tokens * frac)
                if amt > 0:
                    orders.append(self.make_order("sell", m.mint, amt))
        # adds
        for m in held:
            if len(orders) >= 16 or m.mint in self.pending or m.tokens == 0:
                continue
            p, avg = m.price(), m.avg()
            if p <= 0 or avg <= 0 or m.entry_slot is None:
                continue
            since = slot - max(m.entry_slot, m.last_add or m.entry_slot)
            if since < 25:
                continue
            if p < 1.5 * avg:
                continue
            if m.peak > 0 and p < 0.95 * m.peak:
                continue
            buy_q = sum(q for s, b, q in m.trades if b and slot - 30 < s <= slot)
            sell_q = sum(q for s, b, q in m.trades if not b and slot - 30 < s <= slot)
            if buy_q <= sell_q:
                continue
            gain = p / avg - 1.0
            if dd > 0.35 and gain <= 1.0:
                continue
            target_frac = 0.35 if (gain > 1.0 and m.rq / SOL > 25) else 0.15
            room = target_frac * eq - m.cost
            if room <= 0:
                continue
            cap = int(m.rq) * 100 // 10000
            amt = int(min(cap, 0.03 * eq, room, spendable))
            if eq < 7 * SOL:
                amt //= 2
            if amt < MIN_ORDER:
                continue
            orders.append(self.make_order("buy", m.mint, amt))
            m.last_add = slot
            spendable -= amt
        # entries
        committed = len([m for m in held if m.tokens > 0]) + len(
            [k for k, o in self.pending.items()
             if o.get("side") == "buy" and self.mints.get(k) is not None
             and self.mints[k].tokens == 0])
        cands = []
        for mint in touched:
            m = self.mints.get(mint)
            if m is None or mint in self.ever or mint in self.pending or m.tokens > 0:
                continue
            if slot - m.created > 200:
                continue
            reserve_sol = m.rq / SOL
            if reserve_sol < 1 or reserve_sol > 8:
                continue
            if m.trade_count < 3:
                continue
            cap = int(m.rq) * 100 // 10000
            if cap < MIN_ORDER:
                continue
            cands.append(m)
        cands.sort(key=lambda m: (-m.rq, m.mint))
        entered = 0
        for m in cands:
            if entered >= 2 or len(orders) >= 16 or committed >= 5:
                break
            cap = int(m.rq) * 100 // 10000
            amt = int(min(cap, 0.02 * SOL, 0.004 * eq, spendable))
            if amt < MIN_ORDER:
                continue
            orders.append(self.make_order("buy", m.mint, amt))
            self.ever.add(m.mint)
            entered += 1
            committed += 1
            spendable -= amt
        return orders[:16]


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        if kind == "done":
            return
        if kind == "hello":
            try:
                bot.on_hello(msg)
            except Exception:
                pass
            continue
        if kind == "batch":
            seq = msg.get("seq")
            try:
                orders = bot.on_batch(msg)
            except Exception:
                orders = []
            reply = {"type": "reply", "seq": seq, "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()


if __name__ == "__main__":
    main()
