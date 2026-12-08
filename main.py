#!/usr/bin/env python3
"""Deterministic Pump.fun paper-trading bot (stdlib only).

Mechanism: tiny quality-filtered launch probes with tight buy slippage so
late fills after a pump are rejected, then disciplined adds only into
proven strength and mechanical exits.
"""
import json
import sys

SOL = 1_000_000_000
PROBE = 10_000_000          # 0.01 SOL
BUY_SLIPPAGE_BPS = 300
ADD_SLIPPAGE_BPS = 500
SELL_SLIPPAGE_BPS = 1000
MAX_ORDERS = 16
PRUNE_AFTER = 8000


def as_int(value, default=0):
    try:
        if value is None:
            return default
        if isinstance(value, bool):
            return int(value)
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default


def first_int(obj, names, default=None):
    if not isinstance(obj, dict):
        return default
    for name in names:
        if name in obj and obj[name] is not None:
            return as_int(obj[name])
    return default


def first_value(obj, names, default=None):
    if not isinstance(obj, dict):
        return default
    for name in names:
        if name in obj and obj[name] is not None:
            return obj[name]
    return default


class Coin:
    __slots__ = (
        "mint", "created_slot", "creator", "first_price", "price",
        "real_quote", "trades", "trade_count", "last_trade_slot",
        "complete", "peak_since_entry", "entry_slot", "partial_done",
        "harvest_done",
    )

    def __init__(self, mint):
        self.mint = mint
        self.created_slot = None
        self.creator = None
        self.first_price = None
        self.price = None
        self.real_quote = 0
        self.trades = []            # (slot, quote_lamports, is_buy, user)
        self.trade_count = 0
        self.last_trade_slot = None
        self.complete = False
        self.peak_since_entry = None
        self.entry_slot = None
        self.partial_done = set()
        self.harvest_done = set()


class Bot:
    def __init__(self):
        self.coins = {}
        self.positions = {}         # mint -> [token_amount, cost_lamports]
        self.pending = {}           # mint -> order dict
        self.touched = set()
        self.cash = 10 * SOL
        self.initial_equity = None
        self.peak_equity = None
        self.counter = 0
        self.current_slot = 0
        self.held_before = set()

    # ---------- parsing helpers ----------
    def coin(self, mint):
        c = self.coins.get(mint)
        if c is None:
            c = Coin(mint)
            self.coins[mint] = c
        return c

    @staticmethod
    def reserves(event):
        sources = [event]
        nested = event.get("reserves")
        if isinstance(nested, dict):
            sources.append(nested)
        vq = vt = rq = None
        for src in sources:
            if vq is None:
                vq = first_int(src, (
                    "virtual_quote_reserves", "virtual_sol_reserves",
                    "v_quote_reserves", "vq", "quote_reserves",
                    "virtual_quote", "virtual_sol"))
            if vt is None:
                vt = first_int(src, (
                    "virtual_token_reserves", "v_token_reserves", "vt",
                    "token_reserves", "virtual_token"))
            if rq is None:
                rq = first_int(src, (
                    "real_quote_reserves", "real_sol_reserves",
                    "r_quote_reserves", "rq", "real_quote", "real_sol"))
        return vq, vt, rq

    def update_reserves(self, coin, event):
        vq, vt, rq = self.reserves(event)
        if rq is not None:
            coin.real_quote = rq
        if vq is not None and vt:
            coin.price = vq / vt
            if coin.first_price is None:
                coin.first_price = coin.price
        return coin.price

    @staticmethod
    def state_sources(msg):
        sources = [msg]
        for key in ("portfolio", "state", "account", "snapshot"):
            value = msg.get(key)
            if isinstance(value, dict):
                sources.append(value)
        return sources

    def sync_state(self, msg):
        sources = self.state_sources(msg)

        for src in sources:
            cash = first_int(src, ("cash_lamports", "cash", "balance_lamports",
                                   "lamports", "sol_lamports"))
            if cash is not None:
                self.cash = cash
                break

        # Fills and errors both clear the matching pending order.
        for key in ("fills", "errors"):
            items = None
            for src in sources:
                if isinstance(src.get(key), list):
                    items = src[key]
                    break
            if not items:
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                self.apply_fill(item) if key == "fills" else self.clear_pending(item)

        # Authoritative positions, when the harness sends them.
        raw_positions = None
        for src in sources:
            if isinstance(src.get("positions"), (list, dict)):
                raw_positions = src["positions"]
                break
        if raw_positions is not None:
            new_positions = {}
            if isinstance(raw_positions, dict):
                iterable = []
                for mint, value in raw_positions.items():
                    if isinstance(value, dict):
                        row = dict(value)
                        row.setdefault("mint", mint)
                        iterable.append(row)
            else:
                iterable = raw_positions
            for row in iterable:
                if not isinstance(row, dict):
                    continue
                mint = first_value(row, ("mint", "token_mint", "address"))
                if not mint:
                    continue
                tokens = first_int(row, ("token_amount", "tokens", "amount"), 0)
                cost = first_int(row, ("cost_lamports", "cost", "basis_lamports"), 0)
                if tokens > 0:
                    new_positions[str(mint)] = [tokens, cost]
                    coin = self.coin(str(mint))
                    self.update_reserves(coin, row)
            self.positions = new_positions

        # Marks: reserve-shaped marks set price directly; scalar marks are
        # only trusted when they are in the same unit scale as a known price.
        for src in sources:
            marks = src.get("marks")
            if isinstance(marks, dict):
                for mint, mark in marks.items():
                    coin = self.coin(str(mint))
                    if isinstance(mark, dict):
                        self.update_reserves(coin, mark)
                    elif coin.price:
                        try:
                            value = float(mark)
                        except (TypeError, ValueError):
                            continue
                        if value > 0 and 1e-6 < value / coin.price < 1e6:
                            coin.price = value
                            if coin.first_price is None:
                                coin.first_price = value
            elif isinstance(marks, list):
                for mark in marks:
                    if isinstance(mark, dict):
                        mint = first_value(mark, ("mint", "token_mint", "address"))
                        if mint:
                            self.update_reserves(self.coin(str(mint)), mark)

    def clear_pending(self, item):
        client_id = item.get("client_id")
        mint = first_value(item, ("mint", "token_mint", "address"))
        removed = []
        for pending_mint, order in list(self.pending.items()):
            if (client_id is not None and order.get("client_id") == client_id) or \
                    (client_id is None and mint is not None and pending_mint == str(mint)):
                removed.append(pending_mint)
        if not removed and client_id is None and mint is None:
            removed = list(self.pending)
        for pending_mint in removed:
            del self.pending[pending_mint]
        return removed

    def apply_fill(self, fill):
        removed = self.clear_pending(fill)
        mint = first_value(fill, ("mint", "token_mint", "address"))
        if mint is None and removed:
            mint = removed[0]
        if mint is None:
            return
        mint = str(mint)
        side = str(fill.get("side", "")).lower()
        tokens = first_int(fill, ("token_amount", "tokens", "amount"), 0)
        cost = first_int(fill, ("cost_lamports", "quote_lamports",
                                "quote_amount", "cost"), 0)
        coin = self.coin(mint)
        if side == "buy" and tokens > 0:
            old = self.positions.get(mint, [0, 0])
            if old[0] <= 0:
                coin.entry_slot = self.current_slot
                coin.peak_since_entry = coin.price
                coin.partial_done = set()
                coin.harvest_done = set()
            self.positions[mint] = [old[0] + tokens, old[1] + cost]
            self.touched.add(mint)
        elif side == "sell" and tokens > 0:
            old = self.positions.get(mint)
            if old:
                left = old[0] - tokens
                if left <= 0:
                    del self.positions[mint]
                    coin.peak_since_entry = None
                    coin.entry_slot = None
                    coin.partial_done = set()
                    coin.harvest_done = set()
                else:
                    keep_cost = old[1] * left // old[0] if old[0] else 0
                    self.positions[mint] = [left, keep_cost]

    def process_event(self, event):
        if not isinstance(event, dict):
            return
        kind = event.get("event")
        mint = first_value(event, ("mint", "token_mint", "address"))
        if mint is None:
            return
        mint = str(mint)
        coin = self.coin(mint)
        slot = first_int(event, ("slot", "created_slot", "block_slot",
                                 "creation_slot"))
        if slot is not None:
            self.current_slot = max(self.current_slot, slot)

        if kind == "CreateEvent":
            coin.created_slot = slot if slot is not None else self.current_slot
            creator = first_value(event, ("creator", "creator_wallet",
                                          "user", "wallet"))
            if creator is not None:
                coin.creator = str(creator)
            self.update_reserves(coin, event)
            if coin.first_price is None and coin.price is not None:
                coin.first_price = coin.price
        elif kind == "TradeEvent":
            if coin.created_slot is None:
                coin.created_slot = slot if slot is not None else self.current_slot
            quote = first_int(event, ("quote_amount", "quote_lamports",
                                      "sol_amount", "amount"), 0)
            is_buy = event.get("is_buy")
            if is_buy is None:
                is_buy = str(event.get("side", "")).lower() == "buy"
            user = first_value(event, ("user", "trader", "wallet", "buyer",
                                       "seller"))
            trade_slot = slot if slot is not None else self.current_slot
            coin.trades.append((trade_slot, quote, bool(is_buy),
                                str(user) if user is not None else ""))
            coin.trade_count += 1
            coin.last_trade_slot = trade_slot
            self.update_reserves(coin, event)
        elif kind == "CompleteEvent":
            coin.complete = True
            self.update_reserves(coin, event)

    # ---------- accounting ----------
    def equity(self):
        total = self.cash
        for mint, (tokens, cost) in self.positions.items():
            coin = self.coins.get(mint)
            if coin is not None and coin.price:
                total += int(tokens * coin.price)
            else:
                total += cost
        return total

    def pending_buy_total(self):
        return sum(o["quote_lamports_int"] for o in self.pending.values()
                   if o["side"] == "buy")

    def spendable(self, equity):
        free_cash = self.cash - self.pending_buy_total()
        return free_cash - (equity * 20 // 100)

    @staticmethod
    def max_buy(coin):
        return coin.real_quote * 100 // 10000

    def make_order(self, side, mint, amount, slippage):
        self.counter += 1
        client_id = "o%d" % self.counter
        if side == "buy":
            order = {
                "side": "buy",
                "client_id": client_id,
                "mint": mint,
                "quote_lamports": str(int(amount)),
                "max_slippage_bps": slippage,
            }
            self.pending[mint] = dict(order, quote_lamports_int=int(amount))
        else:
            order = {
                "side": "sell",
                "client_id": client_id,
                "mint": mint,
                "token_amount": str(int(amount)),
                "max_slippage_bps": slippage,
            }
            self.pending[mint] = dict(order, quote_lamports_int=0)
        return order

    # ---------- strategy ----------
    def decide(self):
        orders = []
        equity = self.equity()
        if self.initial_equity is None:
            self.initial_equity = equity
        if self.peak_equity is None or equity > self.peak_equity:
            self.peak_equity = equity
        drawdown = 0.0
        if self.peak_equity:
            drawdown = 1.0 - equity / self.peak_equity

        # Track holding episodes: peak resets on open, updates only while
        # held, resets on exit.
        held_now = set(self.positions)
        for mint in held_now - self.held_before:
            coin = self.coin(mint)
            coin.entry_slot = self.current_slot
            coin.peak_since_entry = coin.price
            coin.partial_done = set()
            coin.harvest_done = set()
            self.touched.add(mint)
        for mint in self.held_before - held_now:
            coin = self.coins.get(mint)
            if coin is not None:
                coin.peak_since_entry = None
                coin.entry_slot = None
                coin.partial_done = set()
                coin.harvest_done = set()
        self.held_before = set(held_now)
        for mint in held_now:
            coin = self.coin(mint)
            if coin.price:
                if coin.peak_since_entry is None or coin.price > coin.peak_since_entry:
                    coin.peak_since_entry = coin.price

        # 1) Exits.
        for mint in sorted(self.positions):
            if len(orders) >= MAX_ORDERS:
                break
            if mint in self.pending:
                continue
            tokens, cost = self.positions[mint]
            coin = self.coin(mint)
            if not tokens or not coin.price or not cost:
                continue
            avg = cost / tokens
            price = coin.price
            gain = price / avg if avg else 0.0
            held_slots = 0
            if coin.entry_slot is not None:
                held_slots = self.current_slot - coin.entry_slot
            stale = (coin.last_trade_slot is not None
                     and self.current_slot - coin.last_trade_slot >= 240)
            full = (
                price <= 0.75 * avg
                or (coin.peak_since_entry is not None
                    and coin.peak_since_entry >= 1.4 * avg
                    and price <= 0.85 * coin.peak_since_entry)
                or stale
                or (held_slots > 1500 and gain < 1.10)
            )
            if full:
                orders.append(self.make_order("sell", mint, tokens,
                                              SELL_SLIPPAGE_BPS))
                continue
            fraction = None
            for threshold in (3.0, 1.8):
                if gain >= threshold and threshold not in coin.partial_done:
                    fraction = 0.30
                    coin.partial_done.add(threshold)
                    break
            if fraction is None:
                for level in (68 * SOL, 50 * SOL):
                    if coin.real_quote >= level and level not in coin.harvest_done:
                        fraction = 0.40
                        coin.harvest_done.add(level)
                        break
            if fraction is not None:
                amount = int(tokens * fraction)
                if 0 < amount < tokens:
                    orders.append(self.make_order("sell", mint, amount,
                                                  SELL_SLIPPAGE_BPS))

        # 2) Adds into proven strength only.
        for mint in sorted(self.positions):
            if len(orders) >= MAX_ORDERS:
                break
            if mint in self.pending:
                continue
            tokens, cost = self.positions[mint]
            coin = self.coin(mint)
            if not tokens or not coin.price or not cost:
                continue
            if coin.entry_slot is None or self.current_slot - coin.entry_slot < 25:
                continue
            avg = cost / tokens
            price = coin.price
            gain = price / avg if avg else 0.0
            if gain < 1.35:
                continue
            if coin.peak_since_entry and price < 0.95 * coin.peak_since_entry:
                continue
            buy_volume = sum(q for s, q, is_buy, _u in coin.trades
                             if is_buy and self.current_slot - 30 < s <= self.current_slot)
            sell_volume = sum(q for s, q, is_buy, _u in coin.trades
                              if not is_buy and self.current_slot - 30 < s <= self.current_slot)
            if buy_volume <= sell_volume:
                continue
            if drawdown > 0.35 and gain <= 2.0:
                continue
            target_pct = 35 if (gain > 2.0 and coin.real_quote > 25 * SOL) else 15
            target = equity * target_pct // 100
            room = target - int(tokens * price)
            size = min(self.max_buy(coin), equity * 3 // 100, room,
                       self.spendable(equity))
            if equity < 7 * SOL:
                size //= 2
            if size < PROBE:
                continue
            orders.append(self.make_order("buy", mint, size, ADD_SLIPPAGE_BPS))

        # 3) Fresh launch probes: every quality filter must pass.
        committed = len(self.positions) + sum(
            1 for o in self.pending.values() if o["side"] == "buy")
        entries = 0
        if committed < 5:
            for mint in sorted(self.coins):
                if entries >= 2 or len(orders) >= MAX_ORDERS:
                    break
                if committed + entries >= 5:
                    break
                coin = self.coins[mint]
                if mint in self.touched or mint in self.positions \
                        or mint in self.pending or coin.complete:
                    continue
                if coin.created_slot is None:
                    continue
                if self.current_slot - coin.created_slot > 10:
                    continue
                if not (SOL <= coin.real_quote <= 8 * SOL):
                    continue
                if coin.trade_count < 3:
                    continue
                buys = [(q, u) for _s, q, is_buy, u in coin.trades if is_buy]
                if len({u for _q, u in buys if u}) < 3:
                    continue
                buy_total = sum(q for q, _u in buys)
                if buy_total <= 0:
                    continue
                per_buyer = {}
                for q, u in buys:
                    per_buyer[u] = per_buyer.get(u, 0) + q
                if max(per_buyer.values()) > 0.60 * buy_total:
                    continue
                if coin.creator is not None and \
                        per_buyer.get(coin.creator, 0) > 0.35 * buy_total:
                    continue
                if not coin.price or not coin.first_price:
                    continue
                if coin.price < 1.05 * coin.first_price:
                    continue
                cap = self.max_buy(coin)
                if cap < PROBE:
                    continue
                spendable = self.spendable(equity)
                if spendable < PROBE:
                    continue
                size = min(cap, PROBE, max(PROBE, equity * 4 // 1000),
                           spendable)
                if size < PROBE:
                    continue
                self.touched.add(mint)
                orders.append(self.make_order("buy", mint, size,
                                              BUY_SLIPPAGE_BPS))
                entries += 1

        self.prune()
        return orders

    def prune(self):
        if len(self.coins) <= PRUNE_AFTER:
            return
        keep = set(self.positions) | set(self.pending)
        removable = [c for m, c in self.coins.items() if m not in keep]
        removable.sort(key=lambda c: (c.created_slot is not None,
                                      c.created_slot or 0, c.mint))
        excess = len(self.coins) - PRUNE_AFTER
        for coin in removable[:excess]:
            del self.coins[coin.mint]

    # ---------- protocol ----------
    def handle(self, msg):
        if not isinstance(msg, dict):
            return None
        msg_type = msg.get("type")
        if msg_type == "hello":
            capital = msg.get("capital")
            if isinstance(capital, dict) and "lamports" in capital:
                self.cash = as_int(capital["lamports"])
                self.initial_equity = self.cash
                self.peak_equity = self.cash
            else:
                cash = first_int(msg, ("cash_lamports", "cash"))
                if cash is not None:
                    self.cash = cash
            return None
        if msg_type == "done":
            return None
        if msg_type != "batch":
            return None
        slot = first_int(msg, ("slot", "current_slot"))
        if slot is not None:
            self.current_slot = max(self.current_slot, slot)
        self.sync_state(msg)
        events = msg.get("events")
        if isinstance(events, list):
            for event in events:
                self.process_event(event)
        orders = self.decide()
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
        reply = bot.handle(msg)
        if reply is not None:
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()


if __name__ == "__main__":
    main()
