#!/usr/bin/env python3
"""Deterministic Pump.fun 6H paper-trading bot: probe small, add only to
proven momentum, and leave quickly when the move breaks.

Protocol: hello is stored without a reply, each batch gets exactly one
reply, and done exits without a reply. Event kinds are the full strings
CreateEvent, TradeEvent, and CompleteEvent.
"""

import json
import sys
from fractions import Fraction

LAMPORTS = 1_000_000_000
MIN_ORDER = 10_000_000  # 0.01 SOL
MAX_ORDERS = 16
MAX_COINS = 8000


def as_int(value, default=0):
    if value is None:
        return default
    if isinstance(value, bool):
        return int(value)
    return int(value)


def first_int(mapping, names, default=None):
    for name in names:
        if name in mapping and mapping[name] is not None:
            return as_int(mapping[name])
    return default


class Bot:
    def __init__(self):
        self.capital = 0
        self.cash = None
        self.caps = {}
        self.current_slot = 0
        self.coins = {}
        self.positions = {}
        self.pending = {}
        self.entered = set()
        self.counter = 0
        self.peak_equity = 0
        self.equity = 0

    def coin(self, mint):
        if mint not in self.coins:
            self.coins[mint] = {
                "mint": mint,
                "created_slot": None,
                "first_slot": self.current_slot,
                "last_slot": self.current_slot,
                "virtual_quote_reserves": 0,
                "virtual_token_reserves": 0,
                "real_quote_reserves": 0,
                "real_token_reserves": 0,
                "trades": 0,
                "volume": [],
                "complete": False,
                "touched": False,
                "peak_price": None,
            }
        return self.coins[mint]

    @staticmethod
    def price(coin):
        vt = coin["virtual_token_reserves"]
        vq = coin["virtual_quote_reserves"]
        if vt > 0 and vq > 0:
            return Fraction(vq, vt)
        return None

    def store_hello(self, msg):
        capital = msg.get("capital") or {}
        if isinstance(capital, dict):
            self.capital = as_int(capital.get("lamports"), self.capital)
            cash = first_int(capital, ("cash_lamports", "cash"))
            if cash is not None:
                self.cash = cash
        cash = first_int(msg, ("cash_lamports",))
        if cash is not None:
            self.cash = cash
        if self.cash is None and self.capital:
            self.cash = self.capital
        caps = msg.get("caps") or msg.get("limits") or {}
        if isinstance(caps, dict):
            self.caps = {str(k): as_int(v) for k, v in caps.items()
                         if isinstance(v, (int, str)) and not isinstance(v, bool)}
        self.current_slot = max(self.current_slot, as_int(msg.get("slot")))
        if self.capital:
            self.peak_equity = max(self.peak_equity, self.capital)
            self.equity = self.capital
        for pos in msg.get("positions") or []:
            self.sync_position(pos)

    def sync_position(self, pos):
        if not isinstance(pos, dict):
            return
        mint = pos.get("mint") or pos.get("token") or pos.get("address")
        if not mint:
            return
        tokens = first_int(pos, ("token_amount", "tokens", "amount"), 0)
        cost = first_int(
            pos,
            ("cost_lamports", "total_cost_lamports", "basis_lamports",
             "invested_lamports", "quote_lamports"),
            0,
        )
        if tokens <= 0:
            self.positions.pop(mint, None)
            return
        old = self.positions.get(mint)
        if old is None:
            old = {
                "mint": mint,
                "tokens": tokens,
                "cost": cost,
                "first_buy_slot": self.current_slot,
                "last_buy_slot": self.current_slot - 25,
                "partial_done": set(),
                "harvest_done": set(),
            }
            self.positions[mint] = old
        else:
            old["tokens"] = tokens
            if cost:
                old["cost"] = cost
        self.entered.add(mint)
        self.coin(mint)

    def apply_fill(self, fill, positions_authoritative):
        if not isinstance(fill, dict):
            return
        client_id = fill.get("client_id") or fill.get("clientId")
        mint = fill.get("mint") or fill.get("token") or fill.get("address")
        side = str(fill.get("side") or "").lower()
        pending = None
        if client_id in self.pending:
            pending = self.pending.pop(client_id)
        elif mint:
            for cid, order in list(self.pending.items()):
                if order["mint"] == mint and (not side or order["side"] == side):
                    pending = self.pending.pop(cid)
                    break
        if mint is None and pending is not None:
            mint = pending["mint"]
        if not mint:
            return
        if not side and pending is not None:
            side = pending["side"]
        self.coin(mint)
        if side == "buy":
            self.entered.add(mint)
        if positions_authoritative:
            if side == "buy" and mint in self.positions:
                self.positions[mint]["last_buy_slot"] = self.current_slot
            return
        tokens = first_int(fill, ("token_amount", "tokens", "amount"), 0)
        quote = first_int(
            fill,
            ("cost_lamports", "quote_lamports", "amount_lamports",
             "proceeds_lamports", "lamports"),
            0,
        )
        if side == "buy":
            pos = self.positions.get(mint)
            if pos is None:
                pos = {
                    "mint": mint,
                    "tokens": 0,
                    "cost": 0,
                    "first_buy_slot": self.current_slot,
                    "last_buy_slot": self.current_slot,
                    "partial_done": set(),
                    "harvest_done": set(),
                }
                self.positions[mint] = pos
            pos["tokens"] += tokens
            pos["cost"] += quote
            pos["last_buy_slot"] = self.current_slot
        elif side == "sell" and mint in self.positions:
            pos = self.positions[mint]
            if tokens >= pos["tokens"]:
                del self.positions[mint]
            else:
                if pos["tokens"] > 0:
                    pos["cost"] -= pos["cost"] * tokens // pos["tokens"]
                pos["tokens"] -= tokens

    def apply_errors(self, errors):
        if not errors:
            return
        identified = False
        for err in errors:
            if not isinstance(err, dict):
                continue
            client_id = err.get("client_id") or err.get("clientId")
            mint = err.get("mint") or err.get("token") or err.get("address")
            if client_id in self.pending:
                del self.pending[client_id]
                identified = True
            elif mint:
                for cid, order in list(self.pending.items()):
                    if order["mint"] == mint:
                        del self.pending[cid]
                        identified = True
        if not identified:
            self.pending.clear()

    def apply_event(self, event):
        if not isinstance(event, dict):
            return
        kind = event.get("event")
        mint = event.get("mint") or event.get("token") or event.get("address")
        if not mint:
            return
        slot = as_int(event.get("slot"), self.current_slot)
        self.current_slot = max(self.current_slot, slot)
        coin = self.coin(mint)
        coin["last_slot"] = max(coin["last_slot"], slot)
        coin["touched"] = True
        for field in ("virtual_quote_reserves", "virtual_token_reserves",
                      "real_quote_reserves", "real_token_reserves"):
            if field in event and event[field] is not None:
                coin[field] = as_int(event[field])
        if kind == "CreateEvent":
            if coin["created_slot"] is None:
                coin["created_slot"] = slot
        elif kind == "TradeEvent":
            if coin["created_slot"] is None:
                coin["created_slot"] = coin["first_slot"]
            coin["trades"] += 1
            quote = first_int(event, ("quote_amount", "quote_lamports",
                                      "amount_lamports"), 0)
            is_buy = event.get("is_buy")
            if is_buy is None:
                side = str(event.get("side") or event.get("direction") or
                           event.get("trade_type") or "").lower()
                is_buy = side != "sell"
            coin["volume"].append((slot, quote, bool(is_buy)))
        elif kind == "CompleteEvent":
            coin["complete"] = True
        price = self.price(coin)
        if price is not None and mint in self.positions:
            if coin["peak_price"] is None or price > coin["peak_price"]:
                coin["peak_price"] = price

    def prune(self):
        cutoff = self.current_slot - 30
        for coin in self.coins.values():
            if coin["volume"]:
                coin["volume"] = [v for v in coin["volume"] if v[0] > cutoff]
        if len(self.coins) <= MAX_COINS:
            return
        protected = set(self.positions)
        protected.update(order["mint"] for order in self.pending.values())
        removable = sorted(
            (c for c in self.coins.values() if c["mint"] not in protected),
            key=lambda c: (c["last_slot"], c["mint"]),
        )
        excess = len(self.coins) - MAX_COINS
        for coin in removable[:excess]:
            del self.coins[coin["mint"]]

    def compute_equity(self):
        cash = self.cash
        if cash is None:
            cash = self.capital - sum(p["cost"] for p in self.positions.values())
        total = cash
        for mint, pos in self.positions.items():
            coin = self.coins.get(mint)
            price = self.price(coin) if coin else None
            if price is not None:
                total += int(pos["tokens"] * price)
            else:
                total += pos["cost"]
        self.equity = max(total, 0)
        self.peak_equity = max(self.peak_equity, self.equity)
        return cash

    def next_client_id(self):
        self.counter += 1
        return "o%d" % self.counter

    def make_orders(self):
        cash = self.compute_equity()
        equity = self.equity
        pending_mints = {o["mint"] for o in self.pending.values()}
        pending_buys = sum(o["quote_lamports"] for o in self.pending.values()
                           if o["side"] == "buy")
        free_cash = cash - pending_buys
        spendable = free_cash - equity * 20 // 100
        orders = []
        order_mints = set()
        max_orders = MAX_ORDERS
        for name in ("max_orders_per_batch", "max_orders", "orders_per_batch"):
            if name in self.caps and self.caps[name] > 0:
                max_orders = min(max_orders, self.caps[name])

        def room_for_order(mint):
            return (len(orders) < max_orders and mint not in pending_mints
                    and mint not in order_mints)

        def add_sell(mint, tokens, slippage):
            if tokens <= 0 or not room_for_order(mint):
                return False
            order = {
                "side": "sell",
                "client_id": self.next_client_id(),
                "mint": mint,
                "token_amount": str(int(tokens)),
                "max_slippage_bps": slippage,
            }
            orders.append(order)
            order_mints.add(mint)
            self.pending[order["client_id"]] = {
                "mint": mint, "side": "sell", "quote_lamports": 0,
                "token_amount": int(tokens),
            }
            return True

        def add_buy(mint, quote, slippage):
            nonlocal spendable
            if quote <= 0 or quote > spendable or not room_for_order(mint):
                return False
            order = {
                "side": "buy",
                "client_id": self.next_client_id(),
                "mint": mint,
                "quote_lamports": str(int(quote)),
                "max_slippage_bps": slippage,
            }
            orders.append(order)
            order_mints.add(mint)
            spendable -= quote
            self.pending[order["client_id"]] = {
                "mint": mint, "side": "buy", "quote_lamports": int(quote),
                "token_amount": 0,
            }
            return True

        # Exits, partials, and harvests first.
        for mint in sorted(self.positions):
            pos = self.positions[mint]
            coin = self.coins.get(mint)
            if coin is None or pos["tokens"] <= 0 or pos["cost"] <= 0:
                continue
            price = self.price(coin)
            if price is None:
                continue
            avg = Fraction(pos["cost"], pos["tokens"])
            if coin["peak_price"] is None or price > coin["peak_price"]:
                coin["peak_price"] = price
            peak = coin["peak_price"]
            held_slots = self.current_slot - pos["first_buy_slot"]
            stale = self.current_slot - coin["last_slot"] >= 240
            full_exit = (
                price <= avg * Fraction(80, 100)
                or (peak >= avg * Fraction(140, 100)
                    and price <= peak * Fraction(85, 100))
                or stale
                or (held_slots > 1500 and price < avg * Fraction(110, 100))
            )
            if full_exit:
                add_sell(mint, pos["tokens"], 2000)
                continue
            rq = coin["real_quote_reserves"]
            harvest_level = None
            if rq >= 68 * LAMPORTS and 68 not in pos["harvest_done"]:
                harvest_level = 68
            elif rq >= 50 * LAMPORTS and 50 not in pos["harvest_done"]:
                harvest_level = 50
            if harvest_level is not None:
                if add_sell(mint, pos["tokens"] * 40 // 100, 2000):
                    pos["harvest_done"].add(50)
                    if harvest_level == 68:
                        pos["harvest_done"].add(68)
                continue
            multiple = price / avg if avg > 0 else Fraction(0)
            partial_level = None
            if multiple >= Fraction(30, 10) and 30 not in pos["partial_done"]:
                partial_level = 30
            elif multiple >= Fraction(18, 10) and 18 not in pos["partial_done"]:
                partial_level = 18
            if partial_level is not None:
                if add_sell(mint, pos["tokens"] * 30 // 100, 2000):
                    pos["partial_done"].add(18)
                    if partial_level == 30:
                        pos["partial_done"].add(30)

        # Adds to proven winners.
        drawdown_bad = (
            self.peak_equity > 0
            and equity * 100 < self.peak_equity * 65
        )
        add_candidates = []
        for mint, pos in self.positions.items():
            coin = self.coins.get(mint)
            if coin is None or pos["tokens"] <= 0 or pos["cost"] <= 0:
                continue
            if mint in pending_mints or mint in order_mints:
                continue
            if self.current_slot - pos["last_buy_slot"] < 25:
                continue
            price = self.price(coin)
            if price is None:
                continue
            avg = Fraction(pos["cost"], pos["tokens"])
            if price < avg * Fraction(150, 100):
                continue
            if drawdown_bad and price <= avg * 2:
                continue
            peak = coin["peak_price"] or price
            if price < peak * Fraction(95, 100):
                continue
            buy_vol = sum(q for s, q, b in coin["volume"]
                          if b and s > self.current_slot - 30)
            sell_vol = sum(q for s, q, b in coin["volume"]
                           if not b and s > self.current_slot - 30)
            if buy_vol <= sell_vol:
                continue
            add_candidates.append((-(price / avg), mint))
        for _, mint in sorted(add_candidates):
            pos = self.positions[mint]
            coin = self.coins[mint]
            price = self.price(coin)
            avg = Fraction(pos["cost"], pos["tokens"])
            rq = coin["real_quote_reserves"]
            cap = rq * 100 // 10000
            target_pct = 35 if (price > avg * 2 and rq > 25 * LAMPORTS) else 15
            current_value = int(pos["tokens"] * price)
            room = equity * target_pct // 100 - current_value
            size = min(cap, equity * 3 // 100, room, spendable)
            if equity < 7 * LAMPORTS:
                size //= 2
            if size < MIN_ORDER:
                continue
            if add_buy(mint, size, 3500):
                pos["last_buy_slot"] = self.current_slot

        # Fresh probe entries: one mechanism, escalated only via adds above.
        committed = len(self.positions) + sum(
            1 for o in self.pending.values() if o["side"] == "buy")
        entries = 0
        candidates = []
        for mint, coin in self.coins.items():
            if mint in self.entered or mint in self.positions:
                continue
            if mint in pending_mints or mint in order_mints:
                continue
            if not coin["touched"] or coin["complete"]:
                continue
            created = coin["created_slot"]
            if created is None or self.current_slot - created > 200:
                continue
            rq = coin["real_quote_reserves"]
            if rq < LAMPORTS or rq > 8 * LAMPORTS:
                continue
            if coin["trades"] < 3:
                continue
            cap = rq * 100 // 10000
            if cap < MIN_ORDER:
                continue
            candidates.append((-rq, mint))
        for _, mint in sorted(candidates):
            if entries >= 2 or committed >= 5:
                break
            coin = self.coins[mint]
            cap = coin["real_quote_reserves"] * 100 // 10000
            probe = min(cap, 20_000_000, equity * 4 // 1000, spendable)
            if probe < MIN_ORDER:
                continue
            if add_buy(mint, probe, 3500):
                self.entered.add(mint)
                entries += 1
                committed += 1
        return orders[:max_orders]

    def handle_batch(self, msg):
        seq = msg.get("seq")
        self.current_slot = max(self.current_slot, as_int(msg.get("slot")))
        capital = msg.get("capital") or {}
        if isinstance(capital, dict) and capital.get("lamports") is not None:
            self.capital = as_int(capital["lamports"])
            cash = first_int(capital, ("cash_lamports", "cash"))
            if cash is not None:
                self.cash = cash
        cash = first_int(msg, ("cash_lamports",))
        if cash is not None:
            self.cash = cash
        events = msg.get("events") or msg.get("updates") or msg.get("items") or []
        for event in events:
            self.apply_event(event)
        positions = msg.get("positions")
        fills = msg.get("fills") or msg.get("executions") or []
        for fill in fills:
            self.apply_fill(fill, positions is not None)
        if positions is not None:
            seen = set()
            for pos in positions:
                if isinstance(pos, dict):
                    mint = pos.get("mint") or pos.get("token") or pos.get("address")
                    if mint:
                        seen.add(mint)
                self.sync_position(pos)
            for mint in list(self.positions):
                if mint not in seen:
                    del self.positions[mint]
        self.apply_errors(msg.get("errors") or [])
        self.prune()
        orders = self.make_orders()
        return {"type": "reply", "seq": seq, "orders": orders}


def main():
    bot = Bot()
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
            bot.store_hello(msg)
        elif kind == "batch":
            reply = bot.handle_batch(msg)
            sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
