#!/usr/bin/env python3
"""Deterministic Pump.fun 6H paper-trading bot.

Protocol notes: every u64 quantity (capital, reserves, quote amounts,
account cash, position sizes/costs and fill amounts) arrives as a decimal
string, so all of them are parsed through int().  Plain JSON integers are
also tolerated.  seq/slot/caps/bps arrive as JSON integers.
"""

import json
import sys
from fractions import Fraction

SOL = 1_000_000_000
MIN_ORDER = SOL // 100  # 0.01 SOL
BUY_SLIPPAGE_BPS = 2000
SELL_SLIPPAGE_BPS = 3500
MAX_ORDERS = 16


def u64(value, default=0):
    """Parse a u64 that arrives as a decimal string (ints tolerated)."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return default
        try:
            return int(text)
        except ValueError:
            try:
                return int(float(text))
            except ValueError:
                return default
    return default


def first(mapping, keys):
    for key in keys:
        if isinstance(mapping, dict) and mapping.get(key) is not None:
            return mapping[key]
    return None


def nested_dicts(event):
    out = [event]
    for key in ("reserves", "bonding_curve", "curve", "state", "coin", "token", "data"):
        value = event.get(key)
        if isinstance(value, dict):
            out.append(value)
    return out


def pick(event, keys):
    for mapping in nested_dicts(event):
        value = first(mapping, keys)
        if value is not None:
            return value
    return None


class Coin:
    __slots__ = (
        "mint", "created_slot", "last_seen_slot", "last_trade_slot",
        "vq", "vt", "rq", "rt", "trades", "trade_count", "completed",
        "peak_price",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.created_slot = slot
        self.last_seen_slot = slot
        self.last_trade_slot = slot
        self.vq = 0
        self.vt = 0
        self.rq = 0
        self.rt = 0
        self.trades = []  # (slot, signed quote lamports); buy positive
        self.trade_count = 0
        self.completed = False
        self.peak_price = None

    def price(self):
        if self.vq > 0 and self.vt > 0:
            return Fraction(self.vq, self.vt)
        return None


class Bot:
    def __init__(self):
        self.capital = 10 * SOL
        self.cash = self.capital
        self.cash_known = False
        self.max_orders = MAX_ORDERS
        self.per_order_cap = None
        self.coins = {}
        self.positions = {}  # mint -> {"token": int, "cost": int, "since": slot}
        self.pending = {}  # mint -> {"side": str, "client_id": str, "quote": int, "slot": int}
        self.entered = set()
        self.last_buy_slot = {}
        self.partial_done = {}  # mint -> set of level labels already sold
        self.peak_equity = self.capital
        self.counter = 0
        self.slot = 0

    # ---------- inbound state ----------

    def coin(self, mint, slot):
        coin = self.coins.get(mint)
        if coin is None:
            coin = Coin(mint, slot)
            self.coins[mint] = coin
        return coin

    def apply_hello(self, msg):
        capital = msg.get("capital")
        if isinstance(capital, dict):
            lamports = u64(first(capital, ("lamports", "cash_lamports", "amount")), 0)
            if lamports > 0:
                self.capital = lamports
                if not self.cash_known:
                    self.cash = lamports
                self.peak_equity = max(self.peak_equity, lamports)
        elif capital is not None:
            lamports = u64(capital, 0)
            if lamports > 0:
                self.capital = lamports
                if not self.cash_known:
                    self.cash = lamports
                self.peak_equity = max(self.peak_equity, lamports)
        caps = msg.get("caps") or msg.get("limits") or {}
        if isinstance(caps, dict):
            for key in ("max_orders", "max_orders_per_batch", "orders_per_batch"):
                value = caps.get(key)
                if isinstance(value, int) and value > 0:
                    self.max_orders = min(MAX_ORDERS, value)
            for key in ("max_quote_lamports", "max_quote_per_order_lamports",
                        "per_order_quote_cap_lamports"):
                value = caps.get(key)
                if isinstance(value, int) and value > 0:
                    self.per_order_cap = value

    def apply_event(self, event, batch_slot, touched):
        if not isinstance(event, dict):
            return
        kind = event.get("event") or event.get("kind") or event.get("type") or ""
        mint = pick(event, ("mint", "token_mint", "address", "coin_mint", "id"))
        if not isinstance(mint, str) or not mint:
            return
        slot = event.get("slot")
        slot = slot if isinstance(slot, int) else batch_slot
        coin = self.coin(mint, slot)
        coin.last_seen_slot = max(coin.last_seen_slot, slot)
        touched.add(mint)

        if kind == "CreateEvent":
            coin.created_slot = slot
            coin.completed = False
        elif kind == "CompleteEvent":
            coin.completed = True

        vq = pick(event, ("virtual_quote_reserves", "virtual_quote", "vq"))
        vt = pick(event, ("virtual_token_reserves", "virtual_token", "vt"))
        rq = pick(event, ("real_quote_reserves", "real_quote", "rq"))
        rt = pick(event, ("real_token_reserves", "real_token", "rt"))
        plain_q = pick(event, ("quote_reserves",))
        plain_t = pick(event, ("token_reserves",))
        if vq is None and plain_q is not None:
            vq = plain_q
        if vt is None and plain_t is not None:
            vt = plain_t
        if rq is None and plain_q is not None:
            rq = plain_q
        if rt is None and plain_t is not None:
            rt = plain_t
        if vq is not None and u64(vq) > 0:
            coin.vq = u64(vq)
        if vt is not None and u64(vt) > 0:
            coin.vt = u64(vt)
        if rq is not None:
            coin.rq = u64(rq)
        if rt is not None:
            coin.rt = u64(rt)

        price = coin.price()
        if price is not None and (coin.peak_price is None or price > coin.peak_price):
            coin.peak_price = price

        if kind == "TradeEvent":
            coin.last_trade_slot = max(coin.last_trade_slot, slot)
            coin.trade_count += 1
            quote = u64(pick(event, ("quote_amount", "quote_lamports",
                                     "amount_lamports", "quote")), 0)
            is_buy = pick(event, ("is_buy", "buy"))
            side = pick(event, ("side", "direction", "trade_type"))
            if isinstance(is_buy, bool):
                signed = quote if is_buy else -quote
            elif isinstance(side, str) and side.lower().startswith("s"):
                signed = -quote
            else:
                signed = quote
            coin.trades.append((slot, signed))
            cutoff = slot - 60
            coin.trades = [t for t in coin.trades if t[0] > cutoff]

    def apply_fill(self, fill, slot):
        if not isinstance(fill, dict):
            return
        mint = pick(fill, ("mint", "token_mint", "address"))
        client_id = fill.get("client_id")
        side = fill.get("side")
        # Fills remove the matching pending order.
        for pending_mint, order in list(self.pending.items()):
            if client_id is not None and order["client_id"] == client_id:
                del self.pending[pending_mint]
                mint = mint or pending_mint
                side = side or order["side"]
                break
        else:
            if isinstance(mint, str) and mint in self.pending:
                if side is None or self.pending[mint]["side"] == side:
                    side = side or self.pending[mint]["side"]
                    del self.pending[mint]
        if not isinstance(mint, str) or not mint:
            return
        quote = u64(first(fill, ("quote_lamports", "quote_amount", "quote")), 0)
        token = u64(first(fill, ("token_amount", "token", "amount")), 0)
        status = str(fill.get("status", "")).lower()
        if status in ("rejected", "failed", "error", "cancelled", "canceled"):
            return
        if side == "buy" and token > 0:
            self.entered.add(mint)
            self.last_buy_slot[mint] = slot
            pos = self.positions.get(mint)
            if pos is None:
                self.positions[mint] = {"token": token, "cost": quote, "since": slot}
            else:
                pos["token"] += token
                pos["cost"] += quote
        elif side == "sell" and token > 0:
            pos = self.positions.get(mint)
            if pos is not None:
                if token >= pos["token"]:
                    del self.positions[mint]
                    self.partial_done.pop(mint, None)
                else:
                    pos["cost"] = pos["cost"] * (pos["token"] - token) // pos["token"]
                    pos["token"] -= token

    def apply_account(self, msg, slot):
        account = msg.get("account") if isinstance(msg.get("account"), dict) else {}
        cash = first(account, ("cash_lamports", "lamports", "balance_lamports", "cash"))
        if cash is None:
            cash = first(msg, ("cash_lamports",))
        if cash is not None:
            self.cash = u64(cash)
            self.cash_known = True

        positions = None
        if isinstance(msg.get("positions"), (list, dict)):
            positions = msg["positions"]
        elif isinstance(account.get("positions"), (list, dict)):
            positions = account["positions"]
        if positions is None:
            return
        items = []
        if isinstance(positions, dict):
            for mint, value in positions.items():
                if isinstance(value, dict):
                    entry = dict(value)
                    entry.setdefault("mint", mint)
                    items.append(entry)
        else:
            items = [p for p in positions if isinstance(p, dict)]
        seen = set()
        for entry in items:
            mint = first(entry, ("mint", "token_mint", "address"))
            if not isinstance(mint, str) or not mint:
                continue
            token = u64(first(entry, ("token_amount", "token", "amount")), 0)
            cost = u64(first(entry, ("cost_lamports", "cost_basis_lamports",
                                     "cost", "quote_lamports")), 0)
            if token <= 0:
                continue
            seen.add(mint)
            self.entered.add(mint)
            pos = self.positions.get(mint)
            if pos is None:
                self.positions[mint] = {"token": token, "cost": cost, "since": slot}
                self.last_buy_slot.setdefault(mint, slot)
            else:
                pos["token"] = token
                if cost > 0:
                    pos["cost"] = cost
        for mint in list(self.positions):
            if mint not in seen:
                del self.positions[mint]
                self.partial_done.pop(mint, None)
        # Reconcile pending orders against the authoritative account view.
        for mint, order in list(self.pending.items()):
            if order["side"] == "buy" and mint in seen and order["slot"] < slot:
                del self.pending[mint]
            elif order["side"] == "sell" and mint not in seen:
                del self.pending[mint]

    # ---------- derived values ----------

    def position_value(self, mint, pos):
        coin = self.coins.get(mint)
        if coin is not None and coin.vq > 0 and coin.vt > 0:
            return pos["token"] * coin.vq // coin.vt
        return pos["cost"]

    def equity(self):
        total = self.cash
        for mint, pos in self.positions.items():
            total += self.position_value(mint, pos)
        return total

    def cap_for(self, coin):
        cap = coin.rq * 100 // 10000
        if self.per_order_cap is not None:
            cap = min(cap, self.per_order_cap)
        return cap

    def flow_30(self, coin, slot):
        buys = 0
        sells = 0
        for trade_slot, signed in coin.trades:
            if slot - 30 < trade_slot <= slot:
                if signed >= 0:
                    buys += signed
                else:
                    sells -= signed
        return buys, sells

    def next_client_id(self):
        self.counter += 1
        return "o%d" % self.counter

    def place_buy(self, orders, mint, quote, slot):
        client_id = self.next_client_id()
        orders.append({
            "side": "buy",
            "client_id": client_id,
            "mint": mint,
            "quote_lamports": str(int(quote)),
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        self.pending[mint] = {"side": "buy", "client_id": client_id,
                              "quote": int(quote), "slot": slot}
        self.entered.add(mint)
        self.last_buy_slot[mint] = slot

    def place_sell(self, orders, mint, token, slot):
        client_id = self.next_client_id()
        orders.append({
            "side": "sell",
            "client_id": client_id,
            "mint": mint,
            "token_amount": str(int(token)),
            "max_slippage_bps": SELL_SLIPPAGE_BPS,
        })
        self.pending[mint] = {"side": "sell", "client_id": client_id,
                              "quote": 0, "slot": slot}

    # ---------- decision ----------

    def decide(self, slot, touched):
        orders = []
        # Expire ancient pending orders so a lost fill cannot deadlock a mint.
        for mint, order in list(self.pending.items()):
            if slot - order["slot"] > 300:
                del self.pending[mint]

        equity = self.equity()
        if equity > self.peak_equity:
            self.peak_equity = equity
        drawdown_over_35 = (
            self.peak_equity > 0 and equity * 100 < self.peak_equity * 65
        )
        pending_buys = sum(o["quote"] for o in self.pending.values()
                           if o["side"] == "buy")
        free_cash = self.cash - pending_buys
        spendable = max(0, free_cash - equity // 5)

        def avg_price(pos):
            if pos["token"] > 0 and pos["cost"] > 0:
                return Fraction(pos["cost"], pos["token"])
            return None

        # 1) Full exits.
        exiting = set()
        for mint in sorted(self.positions):
            if len(orders) >= self.max_orders:
                break
            if mint in self.pending:
                continue
            pos = self.positions[mint]
            coin = self.coins.get(mint)
            price = coin.price() if coin else None
            avg = avg_price(pos)
            held_for = slot - pos["since"]
            last_trade = coin.last_trade_slot if coin else pos["since"]
            reason = False
            if price is not None and avg is not None:
                if price <= avg * Fraction(80, 100):
                    reason = True
                elif (coin.peak_price is not None
                        and coin.peak_price >= avg * Fraction(140, 100)
                        and price <= coin.peak_price * Fraction(85, 100)):
                    reason = True
                elif held_for > 1500 and price < avg * Fraction(110, 100):
                    reason = True
            if slot - last_trade >= 240 and held_for >= 240:
                reason = True
            if reason and pos["token"] > 0:
                self.place_sell(orders, mint, pos["token"], slot)
                exiting.add(mint)

        # 2) Partial take-profits and reserve harvests.
        for mint in sorted(self.positions):
            if len(orders) >= self.max_orders:
                break
            if mint in self.pending or mint in exiting:
                continue
            pos = self.positions[mint]
            coin = self.coins.get(mint)
            if coin is None:
                continue
            price = coin.price()
            avg = avg_price(pos)
            if price is None or avg is None:
                continue
            done = self.partial_done.setdefault(mint, set())
            label = None
            pct = 0
            if coin.rq >= 68 * SOL and "harvest68" not in done:
                label, pct = "harvest68", 40
            elif coin.rq >= 50 * SOL and "harvest50" not in done:
                label, pct = "harvest50", 40
            elif price >= avg * 3 and "partial30" not in done:
                label, pct = "partial30", 30
            elif price >= avg * Fraction(18, 10) and "partial18" not in done:
                label, pct = "partial18", 30
            if label is None:
                continue
            amount = pos["token"] * pct // 100
            if amount <= 0:
                continue
            done.add(label)
            self.place_sell(orders, mint, amount, slot)

        # 3) Adds to proven winners.
        add_candidates = []
        for mint, pos in self.positions.items():
            if mint in self.pending or mint in exiting:
                continue
            coin = self.coins.get(mint)
            if coin is None or coin.completed:
                continue
            price = coin.price()
            avg = avg_price(pos)
            if price is None or avg is None or coin.peak_price is None:
                continue
            if slot - self.last_buy_slot.get(mint, pos["since"]) < 25:
                continue
            if price < avg * Fraction(150, 100):
                continue
            if price < coin.peak_price * Fraction(95, 100):
                continue
            buys, sells = self.flow_30(coin, slot)
            if buys <= sells:
                continue
            gain_over_100 = price > avg * 2
            if drawdown_over_35 and not gain_over_100:
                continue
            target_pct = 35 if (gain_over_100 and coin.rq > 25 * SOL) else 15
            room = equity * target_pct // 100 - self.position_value(mint, pos)
            if room <= 0:
                continue
            amount = min(self.cap_for(coin), equity * 3 // 100, room, spendable)
            if equity < 7 * SOL:
                amount //= 2
            if amount < MIN_ORDER:
                continue
            add_candidates.append((-(price / avg), mint, amount))
        add_candidates.sort(key=lambda item: (item[0], item[1]))
        for _neg_ratio, mint, amount in add_candidates:
            if len(orders) >= self.max_orders:
                break
            amount = min(amount, spendable)
            if amount < MIN_ORDER or mint in self.pending:
                continue
            self.place_buy(orders, mint, amount, slot)
            spendable -= amount

        # 4) Fresh probe entries, at most two per batch.
        entries = 0
        candidates = []
        for mint in touched:
            if mint in self.entered or mint in self.positions or mint in self.pending:
                continue
            coin = self.coins.get(mint)
            if coin is None or coin.completed:
                continue
            if slot - coin.created_slot > 200:
                continue
            if coin.rq < 1 * SOL or coin.rq > 8 * SOL:
                continue
            if coin.trade_count < 3:
                continue
            if coin.price() is None:
                continue
            if self.cap_for(coin) < MIN_ORDER:
                continue
            candidates.append((-coin.rq, mint))
        candidates.sort()
        for _neg_rq, mint in candidates:
            if entries >= 2 or len(orders) >= self.max_orders:
                break
            committed_mints = set(self.positions) | set(self.pending)
            if len(committed_mints) >= 5:
                break
            committed = sum(p["cost"] for p in self.positions.values()) + sum(
                o["quote"] for o in self.pending.values() if o["side"] == "buy")
            if committed >= 5 * SOL:
                break
            coin = self.coins[mint]
            probe = min(self.cap_for(coin), 2 * SOL // 100,
                        equity * 4 // 1000, spendable)
            if probe < MIN_ORDER:
                continue
            self.place_buy(orders, mint, probe, slot)
            spendable -= probe
            entries += 1

        # 5) Forget coins unseen for 8000 slots; held or pending ones stay tracked.
        for mint, coin in list(self.coins.items()):
            if mint in self.positions or mint in self.pending:
                continue
            if slot - coin.last_seen_slot > 8000:
                del self.coins[mint]
        return orders

    # ---------- message handling ----------

    def handle(self, msg):
        """Return a reply dict, or None when the stream should end."""
        if not isinstance(msg, dict):
            return {"type": "reply", "seq": 0, "orders": []}
        kind = msg.get("type")
        seq = msg.get("seq")
        seq = seq if isinstance(seq, int) else 0
        if kind == "done":
            return None
        if kind == "hello":
            self.apply_hello(msg)
            return {"type": "reply", "seq": seq, "orders": []}
        if kind != "batch":
            return {"type": "reply", "seq": seq, "orders": []}
        slot = msg.get("slot")
        slot = slot if isinstance(slot, int) else self.slot
        self.slot = slot
        touched = set()
        events = msg.get("events")
        if isinstance(events, list):
            for event in events:
                self.apply_event(event, slot, touched)
        fills = msg.get("fills")
        if isinstance(fills, list):
            for fill in fills:
                self.apply_fill(fill, slot)
        self.apply_account(msg, slot)
        orders = self.decide(slot, touched)
        return {"type": "reply", "seq": seq, "orders": orders}


def main():
    bot = Bot()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        seq = 0
        try:
            msg = json.loads(line)
            if isinstance(msg, dict) and isinstance(msg.get("seq"), int):
                seq = msg["seq"]
            reply = bot.handle(msg)
        except Exception:
            reply = {"type": "reply", "seq": seq, "orders": []}
        if reply is None:
            break
        sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
