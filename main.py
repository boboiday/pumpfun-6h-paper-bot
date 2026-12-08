#!/usr/bin/env python3
import sys
import json
from fractions import Fraction

SOL = 1000000000
# Small probes first; size is earned only after confirmation.
PROBE = 10000000
MIN_ORDER = 10000000


def as_int(value, default=None):
    if value is None:
        return default
    if isinstance(value, bool):
        return int(value)
    try:
        return int(value)
    except Exception:
        try:
            return int(float(value))
        except Exception:
            return default


def pick(obj, names, default=None):
    if not isinstance(obj, dict):
        return default
    for name in names:
        if name in obj and obj[name] is not None:
            return obj[name]
    return default


def pick_int(obj, names, default=None):
    return as_int(pick(obj, names), default)


class MintState:
    __slots__ = (
        "mint", "creator", "created_slot", "first_price", "price", "vq", "vt",
        "rq", "trades", "buyers", "buy_vol", "creator_buy_vol", "recent",
        "last_trade_slot", "completed", "tokens", "avg_cost", "entry_slot",
        "last_buy_slot", "peak", "partial_18", "partial_30", "harvest_50",
        "harvest_68",
    )

    def __init__(self, mint):
        self.mint = mint
        self.creator = None
        self.created_slot = None
        self.first_price = None
        self.price = None
        self.vq = None
        self.vt = None
        self.rq = None
        self.trades = 0
        self.buyers = {}
        self.buy_vol = 0
        self.creator_buy_vol = 0
        self.recent = []
        self.last_trade_slot = None
        self.completed = False
        self.tokens = 0
        self.avg_cost = None
        self.entry_slot = None
        self.last_buy_slot = None
        self.peak = None
        self.partial_18 = False
        self.partial_30 = False
        self.harvest_50 = False
        self.harvest_68 = False


class Bot:
    def __init__(self):
        self.cash = 10 * SOL
        self.mints = {}
        self.pending = {}
        self.pending_by_mint = {}
        self.entered = set()
        self.counter = 0
        self.errors = 0
        self.peak_equity = 10 * SOL
        self.current_slot = 0
        self.reported_equity = None

    def state(self, mint):
        st = self.mints.get(mint)
        if st is None:
            st = MintState(mint)
            self.mints[mint] = st
        return st

    def equity(self):
        if self.reported_equity is not None:
            return self.reported_equity
        total = Fraction(self.cash, 1)
        for st in self.mints.values():
            if st.tokens > 0 and st.price is not None:
                total += st.price * st.tokens
        return int(total)

    def pending_buy_total(self):
        return sum(p["quote"] for p in self.pending.values() if p["side"] == "buy")

    def free_cash(self):
        return self.cash - self.pending_buy_total()

    def spendable(self, eq):
        return self.free_cash() - (eq * 20 // 100)

    def committed_count(self):
        held = sum(1 for st in self.mints.values() if st.tokens > 0)
        pending_buys = sum(1 for p in self.pending.values() if p["side"] == "buy")
        return held + pending_buys

    def committed_capital(self):
        total = self.pending_buy_total()
        for st in self.mints.values():
            if st.tokens > 0 and st.price is not None:
                total += int(st.price * st.tokens)
        return total

    def update_reserves(self, st, obj):
        vq = pick_int(obj, ["virtual_quote_reserves", "virtual_sol_reserves", "vq", "virtual_quote", "virtual_quote_lamports"])
        vt = pick_int(obj, ["virtual_token_reserves", "vt", "virtual_token", "virtual_token_amount"])
        rq = pick_int(obj, ["real_quote_reserves", "real_sol_reserves", "rq", "real_quote", "real_quote_lamports"])
        if vq is not None and vq > 0:
            st.vq = vq
        if vt is not None and vt > 0:
            st.vt = vt
        if rq is not None and rq >= 0:
            st.rq = rq
        if st.vq is not None and st.vt is not None and st.vt > 0:
            st.price = Fraction(st.vq, st.vt)
        else:
            raw_price = pick(obj, ["price_lamports_per_token", "price"])
            if raw_price is not None:
                try:
                    p = Fraction(str(raw_price))
                    if p > 0:
                        st.price = p
                except Exception:
                    pass
        if st.tokens > 0 and st.price is not None:
            if st.peak is None or st.price > st.peak:
                st.peak = st.price

    def event_mint(self, obj):
        mint = pick(obj, ["mint", "mint_address", "token_mint", "address", "coin", "token", "id"])
        return str(mint) if mint is not None else None

    def event_slot(self, obj, fallback):
        slot = pick_int(obj, ["slot", "slot_number", "block_slot", "current_slot"])
        return fallback if slot is None else slot

    def process_event(self, obj, fallback_slot, touched):
        if not isinstance(obj, dict):
            return None
        kind = pick(obj, ["event", "event_type", "kind", "type", "name"])
        kind = str(kind) if kind is not None else ""
        if kind in ("FillEvent", "fill", "Fill", "OrderFill"):
            return obj
        mint = self.event_mint(obj)
        if mint is None:
            return None
        st = self.state(mint)
        slot = self.event_slot(obj, fallback_slot)
        if slot > self.current_slot:
            self.current_slot = slot
        touched.add(mint)
        if kind == "CreateEvent" or kind in ("create", "Create", "created"):
            creator = pick(obj, ["creator", "creator_address", "dev", "authority", "user", "trader"])
            if creator is not None:
                st.creator = str(creator)
            if st.created_slot is None:
                st.created_slot = slot
            self.update_reserves(st, obj)
            if st.first_price is None and st.price is not None:
                st.first_price = st.price
            if st.last_trade_slot is None:
                st.last_trade_slot = slot
        elif kind == "TradeEvent" or kind in ("trade", "Trade", "swap"):
            if st.created_slot is None:
                st.created_slot = slot
            self.update_reserves(st, obj)
            if st.first_price is None and st.price is not None:
                st.first_price = st.price
            st.trades += 1
            st.last_trade_slot = slot
            trader = pick(obj, ["trader", "user", "buyer", "seller", "account", "wallet", "signer", "owner"])
            trader = str(trader) if trader is not None else ""
            side_raw = pick(obj, ["side", "direction", "trade_type", "action"])
            is_buy = pick(obj, ["is_buy", "buy", "isBuy"])
            if isinstance(is_buy, str):
                is_buy = is_buy.lower() in ("true", "1", "buy", "yes")
            elif is_buy is None and side_raw is not None:
                is_buy = str(side_raw).lower() in ("buy", "bought", "long")
            elif is_buy is None:
                is_buy = True
            quote = pick_int(obj, ["quote_amount", "sol_amount", "quote_lamports", "sol_lamports", "lamports", "quote", "amount_lamports"])
            tokens = pick_int(obj, ["token_amount", "tokens", "base_amount", "amount_token"])
            if quote is None and tokens is not None and st.price is not None:
                quote = int(st.price * tokens)
            if quote is None:
                quote = 0
            st.recent.append((slot, bool(is_buy), quote))
            cutoff = slot - 30
            st.recent = [r for r in st.recent if r[0] >= cutoff]
            if is_buy:
                st.buy_vol += quote
                if trader:
                    st.buyers[trader] = st.buyers.get(trader, 0) + quote
                if st.creator is not None and trader == st.creator:
                    st.creator_buy_vol += quote
        elif kind == "CompleteEvent" or kind in ("complete", "Complete", "completed", "graduated"):
            self.update_reserves(st, obj)
            st.completed = True
        else:
            self.update_reserves(st, obj)
            if st.created_slot is None and kind:
                st.created_slot = slot
            if st.first_price is None and st.price is not None:
                st.first_price = st.price
        return None

    def process_mark(self, obj, touched):
        if not isinstance(obj, dict):
            return
        mint = self.event_mint(obj)
        if mint is None:
            return
        st = self.state(mint)
        touched.add(mint)
        self.update_reserves(st, obj)
        if st.first_price is None and st.price is not None:
            st.first_price = st.price

    def process_fill(self, obj):
        if not isinstance(obj, dict):
            return
        client_id = pick(obj, ["client_id", "clientId", "order_id", "id"])
        pending = None
        if client_id is not None:
            pending = self.pending.pop(str(client_id), None)
            if pending is not None and self.pending_by_mint.get(pending["mint"]) == str(client_id):
                del self.pending_by_mint[pending["mint"]]
        mint = self.event_mint(obj)
        if mint is None and pending is not None:
            mint = pending["mint"]
        if mint is None:
            return
        st = self.state(mint)
        self.update_reserves(st, obj)
        status = str(pick(obj, ["status", "result", "state"], "")).lower()
        if status in ("rejected", "failed", "cancelled", "canceled", "expired"):
            return
        side = pick(obj, ["side", "direction", "action"])
        if side is None and pending is not None:
            side = pending["side"]
        side = str(side).lower() if side is not None else "buy"
        quote = pick_int(obj, ["quote_lamports", "quote_amount", "sol_amount", "sol_lamports", "lamports", "filled_quote", "cost_lamports", "proceeds_lamports"])
        tokens = pick_int(obj, ["token_amount", "tokens", "filled_token_amount", "base_amount", "filled_tokens"])
        if side == "buy":
            if quote is None:
                quote = pending["quote"] if pending is not None else 0
            if tokens is None:
                if st.price is not None and st.price > 0:
                    tokens = int(Fraction(quote, 1) / st.price)
                elif pending is not None:
                    tokens = pending.get("est_tokens", 0)
                else:
                    tokens = 0
            if tokens <= 0 or quote <= 0:
                return
            was_flat = st.tokens <= 0
            old_value = Fraction(0, 1)
            if not was_flat and st.avg_cost is not None:
                old_value = st.avg_cost * st.tokens
            st.tokens += tokens
            st.avg_cost = (old_value + quote) / st.tokens
            self.cash -= quote
            if was_flat:
                st.entry_slot = self.current_slot
                st.peak = st.price
                st.partial_18 = False
                st.partial_30 = False
                st.harvest_50 = False
                st.harvest_68 = False
            elif st.price is not None and (st.peak is None or st.price > st.peak):
                st.peak = st.price
            st.last_buy_slot = self.current_slot
            self.entered.add(mint)
        elif side == "sell":
            if tokens is None:
                tokens = pending.get("tokens", 0) if pending is not None else st.tokens
            tokens = min(tokens, st.tokens)
            if tokens <= 0:
                return
            if quote is None:
                if st.price is not None:
                    quote = int(st.price * tokens)
                else:
                    quote = 0
            st.tokens -= tokens
            self.cash += quote
            if st.tokens <= 0:
                st.tokens = 0
                st.avg_cost = None
                st.entry_slot = None
                st.last_buy_slot = None
                st.peak = None
                st.partial_18 = False
                st.partial_30 = False
                st.harvest_50 = False
                st.harvest_68 = False

    def next_id(self, seq):
        self.counter += 1
        return "o" + str(seq) + "-" + str(self.counter)

    def add_buy(self, orders, seq, st, quote, slippage):
        client_id = self.next_id(seq)
        est_tokens = 0
        if st.price is not None and st.price > 0:
            est_tokens = int(Fraction(quote, 1) / st.price)
        self.pending[client_id] = {"mint": st.mint, "side": "buy", "quote": quote, "tokens": 0, "est_tokens": est_tokens}
        self.pending_by_mint[st.mint] = client_id
        orders.append({
            "side": "buy",
            "client_id": client_id,
            "mint": st.mint,
            "quote_lamports": str(quote),
            "max_slippage_bps": slippage,
        })

    def add_sell(self, orders, seq, st, tokens):
        tokens = min(tokens, st.tokens)
        if tokens <= 0:
            return False
        client_id = self.next_id(seq)
        self.pending[client_id] = {"mint": st.mint, "side": "sell", "quote": 0, "tokens": tokens, "est_tokens": tokens}
        self.pending_by_mint[st.mint] = client_id
        orders.append({
            "side": "sell",
            "client_id": client_id,
            "mint": st.mint,
            "token_amount": str(tokens),
            "max_slippage_bps": 1000,
        })
        return True

    def prune(self):
        if len(self.mints) <= 8000:
            return
        removable = []
        for mint, st in self.mints.items():
            if st.tokens <= 0 and mint not in self.pending_by_mint:
                removable.append((st.created_slot if st.created_slot is not None else 0, mint))
        removable.sort()
        excess = len(self.mints) - 8000
        for _, mint in removable[:excess]:
            del self.mints[mint]

    def decide(self, seq, touched):
        orders = []
        if self.errors >= 16:
            return orders
        eq = self.equity()
        if eq > self.peak_equity:
            self.peak_equity = eq
        drawdown_bad = self.peak_equity > 0 and eq * 100 < self.peak_equity * 65

        for mint in sorted(self.mints.keys()):
            st = self.mints[mint]
            if st.tokens <= 0 or mint in self.pending_by_mint:
                continue
            if st.price is None or st.avg_cost is None or st.avg_cost <= 0:
                continue
            if st.peak is None or st.price > st.peak:
                st.peak = st.price
            held = self.current_slot - st.entry_slot if st.entry_slot is not None else 0
            sell_tokens = None
            if st.price <= st.avg_cost * Fraction(85, 100):
                sell_tokens = st.tokens
            elif st.peak is not None and st.peak >= st.avg_cost * Fraction(140, 100) and st.price <= st.peak * Fraction(85, 100):
                sell_tokens = st.tokens
            elif st.last_trade_slot is not None and self.current_slot - st.last_trade_slot >= 240:
                sell_tokens = st.tokens
            elif held > 1500 and st.price < st.avg_cost * Fraction(110, 100):
                sell_tokens = st.tokens
            elif not st.partial_30 and st.price >= st.avg_cost * Fraction(300, 100):
                st.partial_30 = True
                st.partial_18 = True
                sell_tokens = st.tokens * 30 // 100
            elif not st.partial_18 and st.price >= st.avg_cost * Fraction(180, 100):
                st.partial_18 = True
                sell_tokens = st.tokens * 30 // 100
            elif not st.harvest_68 and st.rq is not None and st.rq >= 68 * SOL:
                st.harvest_68 = True
                st.harvest_50 = True
                sell_tokens = st.tokens * 40 // 100
            elif not st.harvest_50 and st.rq is not None and st.rq >= 50 * SOL:
                st.harvest_50 = True
                sell_tokens = st.tokens * 40 // 100
            if sell_tokens is not None and sell_tokens > 0:
                self.add_sell(orders, seq, st, sell_tokens)

        for mint in sorted(self.mints.keys()):
            st = self.mints[mint]
            if st.tokens <= 0 or mint in self.pending_by_mint or st.completed:
                continue
            if st.price is None or st.avg_cost is None or st.avg_cost <= 0 or st.rq is None:
                continue
            if st.last_buy_slot is None or self.current_slot - st.last_buy_slot < 25:
                continue
            gain100 = st.price >= st.avg_cost * 2
            if drawdown_bad and not gain100:
                continue
            if st.price < st.avg_cost * Fraction(160, 100):
                continue
            if st.peak is None or st.price < st.peak * Fraction(95, 100):
                continue
            cutoff = self.current_slot - 30
            buy30 = sum(q for slot, is_buy, q in st.recent if is_buy and slot >= cutoff)
            sell30 = sum(q for slot, is_buy, q in st.recent if not is_buy and slot >= cutoff)
            if buy30 <= sell30:
                continue
            target_pct = 20 if gain100 and st.rq > 25 * SOL else 8
            target = eq * target_pct // 100
            current_value = int(st.price * st.tokens)
            room = target - current_value
            if room < MIN_ORDER:
                continue
            cap = st.rq * 100 // 10000
            add_cap = eq * 15 // 1000
            if eq < 7 * SOL:
                add_cap //= 2
            quote = min(cap, add_cap, room, self.spendable(eq))
            if quote < MIN_ORDER:
                continue
            self.add_buy(orders, seq, st, quote, 500)

        entries = 0
        for mint in sorted(touched):
            if entries >= 2:
                break
            if self.committed_count() >= 5 or self.committed_capital() >= 5 * SOL:
                break
            st = self.mints.get(mint)
            if st is None or st.completed or mint in self.entered:
                continue
            if mint in self.pending_by_mint or st.tokens > 0:
                continue
            if st.created_slot is None or self.current_slot - st.created_slot > 3:
                continue
            if st.rq is None or st.rq < 2 * SOL or st.rq > 8 * SOL:
                continue
            if st.trades < 3 or len(st.buyers) < 3 or st.buy_vol <= 0:
                continue
            if max(st.buyers.values()) * 100 > st.buy_vol * 50:
                continue
            if st.creator_buy_vol * 100 > st.buy_vol * 25:
                continue
            if st.price is None or st.first_price is None or st.first_price <= 0:
                continue
            if st.price < st.first_price * Fraction(108, 100):
                continue
            cap = st.rq * 100 // 10000
            if cap < MIN_ORDER:
                continue
            quote = min(cap, PROBE, eq * 4 // 1000, self.spendable(eq))
            if quote < MIN_ORDER:
                continue
            self.entered.add(mint)
            self.add_buy(orders, seq, st, quote, 300)
            entries += 1
        self.prune()
        return orders

    def handle_hello(self, obj):
        cash = pick_int(obj, ["starting_balance_lamports", "balance_lamports", "cash_lamports", "starting_cash_lamports", "balance", "cash"])
        if cash is not None and cash > 0:
            self.cash = cash
            self.peak_equity = cash
        slot = pick_int(obj, ["slot", "current_slot"])
        if slot is not None:
            self.current_slot = slot

    def handle_batch(self, obj):
        seq = pick_int(obj, ["seq", "sequence", "batch_seq"], 0)
        batch_slot = pick_int(obj, ["slot", "current_slot", "slot_number"])
        fallback_slot = batch_slot if batch_slot is not None else seq
        if batch_slot is not None and batch_slot > self.current_slot:
            self.current_slot = batch_slot
        cash = pick_int(obj, ["cash_lamports", "balance_lamports", "cash", "balance"])
        if cash is not None and cash >= 0:
            self.cash = cash
        eq = pick_int(obj, ["equity_lamports", "equity", "net_worth_lamports"])
        self.reported_equity = eq if eq is not None and eq > 0 else None
        touched = set()
        fills = []
        events = pick(obj, ["events", "items", "updates", "batch", "trades"], [])
        if isinstance(events, list):
            for event in events:
                fill = self.process_event(event, fallback_slot, touched)
                if fill is not None:
                    fills.append(fill)
        marks = pick(obj, ["marks", "prices", "mark"], [])
        if isinstance(marks, list):
            for mark in marks:
                self.process_mark(mark, touched)
        elif isinstance(marks, dict):
            self.process_mark(marks, touched)
        raw_fills = pick(obj, ["fills", "fill", "executions"], [])
        if isinstance(raw_fills, list):
            fills.extend(raw_fills)
        elif isinstance(raw_fills, dict):
            fills.append(raw_fills)
        for fill in fills:
            self.process_fill(fill)
        if batch_slot is None and self.current_slot < seq:
            self.current_slot = seq
        orders = self.decide(seq, touched)
        self.reported_equity = None
        return {"type": "reply", "seq": seq, "orders": orders}


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            bot.errors += 1
            continue
        if not isinstance(obj, dict):
            bot.errors += 1
            continue
        kind = pick(obj, ["type", "kind", "event"])
        kind = str(kind) if kind is not None else ""
        try:
            if kind == "hello":
                bot.handle_hello(obj)
            elif kind == "done":
                continue
            elif kind == "batch":
                reply = bot.handle_batch(obj)
                out.write(json.dumps(reply, separators=(",", ":"), sort_keys=False) + "\n")
                out.flush()
            elif "seq" in obj and ("events" in obj or "marks" in obj or "fills" in obj):
                reply = bot.handle_batch(obj)
                out.write(json.dumps(reply, separators=(",", ":"), sort_keys=False) + "\n")
                out.flush()
            else:
                bot.errors += 1
        except Exception:
            bot.errors += 1
            if kind == "batch":
                seq = pick_int(obj, ["seq", "sequence", "batch_seq"], 0)
                reply = {"type": "reply", "seq": seq, "orders": []}
                out.write(json.dumps(reply, separators=(",", ":")) + "\n")
                out.flush()


if __name__ == "__main__":
    main()
