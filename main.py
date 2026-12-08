#!/usr/bin/env python3
"""Deterministic Pump.fun 6H paper-trading bot (stdlib only).

Mechanism: small momentum probes on fresh, actively traded coins; scale in
only on confirmed strength near the peak *since entry*; exit fast on a stop,
a trailing give-back from that same since-entry peak, staleness, or age, and
bank partials into strength / deepening liquidity.

Peak discipline (the point of this revision): ``peak_since_entry`` is set to
the current price when a position first appears, is updated only while the
position is held, and is discarded when the position fully exits. Prices
seen before entry never contaminate the trailing stop.
"""

import json
import sys
from fractions import Fraction

SOL = 1_000_000_000
PROBE = 10_000_000            # 0.01 SOL
MIN_ORDER = 10_000_000        # 0.01 SOL
MAX_ORDERS = 16
MAX_ENTRIES = 2
MAX_COMMITTED = 5
PRUNE_AT = 8000


def as_int(value):
    """Parse a u64 that may arrive as a string; return None if unusable."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None


def first_int(obj, names):
    if not isinstance(obj, dict):
        return None
    for name in names:
        if name in obj:
            parsed = as_int(obj.get(name))
            if parsed is not None:
                return parsed
    return None


def first_value(obj, names):
    if not isinstance(obj, dict):
        return None
    for name in names:
        if obj.get(name) is not None:
            return obj[name]
    return None


def mint_of(obj):
    value = first_value(obj, ("mint", "token_mint", "coin", "address", "token"))
    return value if isinstance(value, str) and value else None


def slot_of(obj):
    return first_int(obj, ("slot", "slot_number", "block_slot", "current_slot"))


class Coin:
    __slots__ = ("mint", "first_slot", "create_slot", "last_trade_slot",
                 "trades", "price", "real_quote", "complete", "volume")

    def __init__(self, mint, slot):
        self.mint = mint
        self.first_slot = slot
        self.create_slot = None
        self.last_trade_slot = None
        self.trades = 0
        self.price = None        # Fraction: lamports per raw token unit
        self.real_quote = None   # real_quote reserves only, in lamports
        self.complete = False
        self.volume = []         # (slot, buy_quote, sell_quote)


class Episode:
    """Per-holding state; created when a position appears, dropped on exit."""
    __slots__ = ("entry_slot", "peak_since_entry", "last_buy_slot",
                 "partials_done", "harvests_done")

    def __init__(self, slot, price):
        self.entry_slot = slot
        # Peak starts at the price when the position first appears.
        self.peak_since_entry = price
        self.last_buy_slot = slot
        self.partials_done = set()
        self.harvests_done = set()


class Bot:
    def __init__(self):
        self.coins = {}          # mint -> Coin (insertion = touched order)
        self.episodes = {}       # mint -> Episode, only while held
        self.pending = {}        # mint -> order record (one per mint)
        self.ever_entered = set()
        self.cash = 10 * SOL
        self.equity_peak = 10 * SOL
        self.counter = 0
        self.slot = 0

    # ---------- market data ----------

    def coin(self, mint, slot):
        coin = self.coins.get(mint)
        if coin is None:
            coin = Coin(mint, slot)
            self.coins[mint] = coin
        return coin

    def apply_reserves(self, coin, event):
        reserves = event.get("reserves") if isinstance(event, dict) else None
        sources = [reserves, event] if isinstance(reserves, dict) else [event]
        vq = vt = rq = None
        for src in sources:
            if vq is None:
                vq = first_int(src, ("virtual_quote", "virtual_quote_reserves",
                                     "virtual_quote_lamports"))
            if vt is None:
                vt = first_int(src, ("virtual_token", "virtual_token_reserves",
                                     "virtual_token_amount"))
            if rq is None:
                rq = first_int(src, ("real_quote", "real_quote_reserves",
                                     "real_quote_lamports"))
        if vq is not None and vt is not None and vq > 0 and vt > 0:
            coin.price = Fraction(vq, vt)
        if rq is not None:
            coin.real_quote = rq

    def apply_event(self, event):
        if not isinstance(event, dict):
            return
        kind = event.get("event")
        mint = mint_of(event)
        if mint is None:
            return
        slot = slot_of(event)
        if slot is None:
            slot = self.slot
        self.slot = max(self.slot, slot)
        coin = self.coin(mint, slot)
        # Capital is parsed for completeness; reserves drive decisions.
        capital = event.get("capital")
        if isinstance(capital, dict):
            as_int(capital.get("lamports"))
        self.apply_reserves(coin, event)
        if kind == "CreateEvent":
            if coin.create_slot is None:
                coin.create_slot = slot
        elif kind == "TradeEvent":
            coin.trades += 1
            coin.last_trade_slot = slot
            quote = first_int(event, ("quote_amount", "quote_lamports",
                                      "sol_amount", "amount_lamports")) or 0
            is_buy = self.trade_is_buy(event)
            if is_buy is True:
                coin.volume.append((slot, quote, 0))
            elif is_buy is False:
                coin.volume.append((slot, 0, quote))
            if len(coin.volume) > 512:
                coin.volume = coin.volume[-256:]
        elif kind == "CompleteEvent":
            coin.complete = True

    @staticmethod
    def trade_is_buy(event):
        flag = first_value(event, ("is_buy", "buy", "isBuy"))
        if isinstance(flag, bool):
            return flag
        side = first_value(event, ("side", "direction", "trade_side",
                                   "trade_type", "action"))
        if isinstance(side, str):
            lowered = side.lower()
            if "buy" in lowered:
                return True
            if "sell" in lowered:
                return False
        return None

    # ---------- portfolio ----------

    def portfolio_sources(self, msg):
        sources = [msg]
        for key in ("portfolio", "state", "account", "wallet"):
            value = msg.get(key)
            if isinstance(value, dict):
                sources.append(value)
        return sources

    def apply_fills(self, msg):
        fills = []
        for src in self.portfolio_sources(msg):
            value = src.get("fills")
            if isinstance(value, list):
                fills.extend(value)
        for fill in fills:
            if not isinstance(fill, dict):
                continue
            # Parse fill amounts (u64 strings) even though removal is key.
            first_int(fill, ("token_amount", "quote_amount", "cost_lamports",
                             "quote_lamports", "amount"))
            client_id = fill.get("client_id")
            mint = mint_of(fill)
            target = None
            if client_id is not None:
                for pending_mint, record in self.pending.items():
                    if record["client_id"] == client_id:
                        target = pending_mint
                        break
            if target is None and mint in self.pending:
                target = mint
            if target is not None:
                record = self.pending.pop(target)
                if record["side"] == "buy":
                    self.ever_entered.add(target)
                    episode = self.episodes.get(target)
                    if episode is not None:
                        episode.last_buy_slot = self.slot

    def parse_positions(self, msg):
        positions = {}
        raw = None
        for src in self.portfolio_sources(msg):
            value = first_value(src, ("positions", "holdings", "tokens"))
            if value is not None:
                raw = value
                break
        items = []
        if isinstance(raw, dict):
            items = [(mint, value) for mint, value in raw.items()]
        elif isinstance(raw, list):
            items = [(mint_of(value), value) for value in raw
                     if isinstance(value, dict)]
        for mint, value in items:
            if not mint:
                continue
            if isinstance(value, dict):
                token = first_int(value, ("token_amount", "balance",
                                          "amount", "tokens"))
                cost = first_int(value, ("cost_lamports",
                                         "cost_basis_lamports",
                                         "total_cost_lamports", "cost"))
                avg_raw = first_value(value, ("avg_cost", "average_cost",
                                              "entry_price",
                                              "avg_cost_lamports_per_token"))
            else:
                token, cost, avg_raw = as_int(value), None, None
            if token is None or token <= 0:
                continue
            avg = None
            if cost is not None and cost > 0:
                avg = Fraction(cost, token)
            elif avg_raw is not None:
                try:
                    avg = Fraction(str(avg_raw))
                except (ValueError, ZeroDivisionError):
                    avg = None
            positions[mint] = {"token": token, "cost": cost, "avg": avg}
        return positions

    def reconcile(self, msg):
        for src in self.portfolio_sources(msg):
            cash = first_int(src, ("cash_lamports", "free_cash_lamports",
                                   "balance_lamports", "cash"))
            if cash is not None:
                self.cash = cash
                break
        self.apply_fills(msg)
        positions = self.parse_positions(msg)
        # Positions that vanished: full exit happened, reset episode/peak.
        for mint in list(self.episodes):
            if mint not in positions:
                del self.episodes[mint]
                record = self.pending.get(mint)
                if record is not None and record["side"] == "sell":
                    del self.pending[mint]
        for mint, position in positions.items():
            coin = self.coin(mint, self.slot)
            price = coin.price
            episode = self.episodes.get(mint)
            if episode is None:
                # First appearance: peak_since_entry starts at this price.
                self.episodes[mint] = Episode(self.slot, price)
                self.ever_entered.add(mint)
            else:
                # Update the peak only while the position is held.
                if price is not None:
                    if episode.peak_since_entry is None:
                        episode.peak_since_entry = price
                    elif price > episode.peak_since_entry:
                        episode.peak_since_entry = price
            record = self.pending.get(mint)
            if record is not None:
                before = record.get("token_before") or 0
                if record["side"] == "buy" and position["token"] > before:
                    del self.pending[mint]
                elif record["side"] == "sell" and position["token"] < before:
                    del self.pending[mint]
        return positions

    # ---------- accounting helpers ----------

    def equity(self, msg, positions):
        for src in self.portfolio_sources(msg):
            stated = first_int(src, ("equity_lamports", "equity"))
            if stated is not None and stated > 0:
                return stated
        total = self.cash
        for mint, position in positions.items():
            coin = self.coins.get(mint)
            if coin is not None and coin.price is not None:
                total += int(coin.price * position["token"])
            elif position["cost"]:
                total += position["cost"]
        return total

    def spendable(self, equity):
        pending_buys = sum(r["amount"] for r in self.pending.values()
                           if r["side"] == "buy")
        return self.cash - pending_buys - equity * 20 // 100

    @staticmethod
    def max_buy(coin):
        if coin is None or coin.real_quote is None:
            return 0
        return coin.real_quote * 100 // 10000

    def next_id(self):
        self.counter += 1
        return "o%d" % self.counter

    def buy_order(self, mint, amount, token_before):
        client_id = self.next_id()
        self.pending[mint] = {"side": "buy", "amount": amount,
                              "client_id": client_id, "slot": self.slot,
                              "token_before": token_before}
        self.ever_entered.add(mint)
        return {"side": "buy", "client_id": client_id, "mint": mint,
                "quote_lamports": str(amount), "max_slippage_bps": 2000}

    def sell_order(self, mint, token_amount, token_before):
        client_id = self.next_id()
        self.pending[mint] = {"side": "sell", "amount": token_amount,
                              "client_id": client_id, "slot": self.slot,
                              "token_before": token_before}
        return {"side": "sell", "client_id": client_id, "mint": mint,
                "token_amount": str(token_amount), "max_slippage_bps": 3500}

    # ---------- decisions ----------

    def exits(self, positions, orders):
        for mint in sorted(positions):
            if len(orders) >= MAX_ORDERS:
                return
            if mint in self.pending:
                continue
            position = positions[mint]
            coin = self.coins.get(mint)
            episode = self.episodes.get(mint)
            if coin is None or episode is None:
                continue
            price, avg = coin.price, position["avg"]
            peak = episode.peak_since_entry
            full = False
            if price is not None and avg is not None and avg > 0:
                if price <= avg * Fraction(75, 100):
                    full = True
                elif (peak is not None and peak >= avg * Fraction(140, 100)
                      and price <= peak * Fraction(85, 100)):
                    full = True
                elif (self.slot - episode.entry_slot > 1500
                      and price < avg * Fraction(110, 100)):
                    full = True
            if not full:
                last_trade = coin.last_trade_slot
                baseline = episode.entry_slot
                if last_trade is not None:
                    baseline = max(baseline, last_trade)
                if self.slot - baseline >= 240:
                    full = True
            if full:
                orders.append(self.sell_order(mint, position["token"],
                                              position["token"]))
                continue
            if price is None or avg is None or avg <= 0:
                continue
            ratio = price / avg
            partial = None
            for threshold, key in ((Fraction(300, 100), "3.0"),
                                   (Fraction(180, 100), "1.8")):
                if ratio >= threshold and key not in episode.partials_done:
                    partial = key
                    break
            if partial is not None:
                amount = position["token"] * 30 // 100
                if amount > 0:
                    episode.partials_done.add(partial)
                    orders.append(self.sell_order(mint, amount,
                                                  position["token"]))
                continue
            if coin.real_quote is not None:
                for level in (68 * SOL, 50 * SOL):
                    if (coin.real_quote >= level
                            and level not in episode.harvests_done):
                        amount = position["token"] * 40 // 100
                        if amount > 0:
                            episode.harvests_done.add(level)
                            orders.append(self.sell_order(
                                mint, amount, position["token"]))
                        break

    def adds(self, positions, equity, drawdown, orders):
        for mint in sorted(positions):
            if len(orders) >= MAX_ORDERS:
                return
            if mint in self.pending:
                continue
            position = positions[mint]
            coin = self.coins.get(mint)
            episode = self.episodes.get(mint)
            if coin is None or episode is None or coin.complete:
                continue
            price, avg = coin.price, position["avg"]
            peak = episode.peak_since_entry
            if price is None or avg is None or avg <= 0 or peak is None:
                continue
            if self.slot - episode.entry_slot < 25:
                continue
            if self.slot - episode.last_buy_slot < 25:
                continue
            if price < avg * Fraction(135, 100):
                continue
            if price < peak * Fraction(95, 100):
                continue
            buy_vol = sell_vol = 0
            for slot, bought, sold in coin.volume:
                if slot > self.slot - 30:
                    buy_vol += bought
                    sell_vol += sold
            if buy_vol <= sell_vol:
                continue
            gain = price / avg - 1
            if drawdown > Fraction(35, 100) and gain <= 1:
                continue
            target_pct = 15
            if gain > 1 and coin.real_quote is not None \
                    and coin.real_quote > 25 * SOL:
                target_pct = 35
            room = equity * target_pct // 100 - int(price * position["token"])
            amount = min(self.max_buy(coin), equity * 3 // 100, room,
                         self.spendable(equity))
            if equity < 7 * SOL:
                amount //= 2
            if amount < MIN_ORDER:
                continue
            episode.last_buy_slot = self.slot
            orders.append(self.buy_order(mint, amount, position["token"]))

    def entries(self, positions, equity, orders):
        committed = len(positions) + sum(
            1 for mint, r in self.pending.items()
            if r["side"] == "buy" and mint not in positions)
        made = 0
        # Candidates in touched order, sorted by mint only: no reserve
        # ranking, so the choice is deterministic and not liquidity-led.
        for mint in sorted(self.coins):
            if made >= MAX_ENTRIES or len(orders) >= MAX_ORDERS:
                return
            if committed >= MAX_COMMITTED:
                return
            if mint in positions or mint in self.pending:
                continue
            if mint in self.ever_entered:
                continue
            coin = self.coins[mint]
            if coin.complete or coin.trades < 3:
                continue
            born = coin.create_slot
            if born is None:
                born = coin.first_slot
            if born is not None and self.slot - born > 200:
                continue
            rq = coin.real_quote
            if rq is None or rq < 1 * SOL or rq > 8 * SOL:
                continue
            cap = self.max_buy(coin)
            if cap < MIN_ORDER:
                continue
            spendable = self.spendable(equity)
            if spendable < MIN_ORDER:
                continue
            amount = min(cap, PROBE, equity * 4 // 1000)
            if amount < PROBE:
                amount = PROBE
            orders.append(self.buy_order(mint, amount, 0))
            made += 1
            committed += 1

    def prune(self, positions):
        # Bound memory on long replays: forget the oldest untouched coins
        # first, never anything held, pending, or mid-episode.
        if len(self.coins) <= PRUNE_AT:
            return
        excess = len(self.coins) - PRUNE_AT
        for mint in list(self.coins):
            if excess <= 0:
                break
            if mint in positions or mint in self.pending \
                    or mint in self.episodes:
                continue
            del self.coins[mint]
            excess -= 1

    def handle_batch(self, msg):
        slot = slot_of(msg)
        if slot is not None:
            self.slot = max(self.slot, slot)
        events = msg.get("events")
        if isinstance(events, list):
            for event in events:
                try:
                    self.apply_event(event)
                except Exception:
                    continue
        positions = self.reconcile(msg)
        equity = self.equity(msg, positions)
        if equity > self.equity_peak:
            self.equity_peak = equity
        drawdown = Fraction(0)
        if self.equity_peak > 0 and equity < self.equity_peak:
            drawdown = Fraction(self.equity_peak - equity, self.equity_peak)
        orders = []
        self.exits(positions, orders)
        self.adds(positions, equity, drawdown, orders)
        self.entries(positions, equity, orders)
        self.prune(positions)
        return orders[:MAX_ORDERS]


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
        kind = first_value(msg, ("type", "kind", "op"))
        if kind == "hello":
            try:
                bot.reconcile(msg)
            except Exception:
                pass
            continue
        if kind == "done":
            return
        if kind == "batch":
            seq = msg.get("seq")
            try:
                orders = bot.handle_batch(msg)
            except Exception:
                orders = []
            reply = {"type": "reply", "seq": seq, "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()


if __name__ == "__main__":
    main()
