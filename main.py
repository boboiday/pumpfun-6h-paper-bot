#!/usr/bin/env python3
import sys, json, math
from collections import deque

SOL = 1_000_000_000
MIN_RT = 10_000_000

def I(x, d=0):
    try: return int(x)
    except Exception: return d

class Mint:
    __slots__=("created","creator","vq","vt","rq","complete","first","peak","last_trade","hist","flow","entries","last_exit_slot","last_exit_price","p18","p30","h50","h68","peak_entry","since","last_add")
    def __init__(self, slot, creator):
        self.created=slot; self.creator=creator or ""
        self.vq=0; self.vt=0; self.rq=0; self.complete=False
        self.first=0.0; self.peak=0.0; self.last_trade=slot
        self.hist=deque(maxlen=400); self.flow=deque()
        self.entries=0; self.last_exit_slot=-10**9; self.last_exit_price=0.0
        self.p18=False; self.p30=False; self.h50=False; self.h68=False
        self.peak_entry=0.0; self.since=None; self.last_add=-10**9
    def price(self):
        return self.vq/self.vt if self.vt>0 and self.vq>0 else 0.0

class Bot:
    def __init__(self):
        self.cash=10*SOL; self.pos={}; self.mints={}; self.pending={}
        self.tx=0; self.max_open=5; self.seq_oid=0; self.start_slot=None
        self.peak_eq=float(10*SOL); self.round_trips=0; self.total_entries=0
        self.exited_cost={}
    def oid(self):
        self.seq_oid+=1; return "o%d"%self.seq_oid
    def get(self,mint,slot,creator=""):
        m=self.mints.get(mint)
        if m is None:
            m=Mint(slot,creator); self.mints[mint]=m
        if creator and not m.creator: m.creator=creator
        return m
    def equity(self):
        eq=float(self.cash)
        for mint,p in self.pos.items():
            m=self.mints.get(mint)
            if m and m.price()>0: eq+=p[0]*m.price()
            else: eq+=p[1]
        return eq
    def committed(self):
        s=set(self.pos.keys())
        for v in self.pending.values():
            if v[0]=="buy": s.add(v[1])
        return s
    def free_cash(self):
        used=sum(v[2]+self.tx for v in self.pending.values() if v[0]=="buy")
        return self.cash-used
    def flow_stats(self,m,slot,window):
        buy=sell=0; buyers={}; trades=0; creator_sell=False; top=0
        for (sl,is_buy,amt,user) in m.flow:
            if slot-sl>window: continue
            trades+=1
            if is_buy:
                buy+=amt; buyers[user]=buyers.get(user,0)+amt
            else:
                sell+=amt
                if user and user==m.creator: creator_sell=True
        if buyers: top=max(buyers.values())
        return buy,sell,len(buyers),trades,top,creator_sell
    def price_ago(self,m,slot,window):
        target=slot-window; best=None
        for sl,pr in m.hist:
            if sl<=target: best=pr
            else: break
        if best is None and m.hist: best=m.hist[0][1]
        return best or 0.0
    def candidate(self,mint,m,slot,eq,breadth):
        if m.complete or mint in self.pos: return None
        if any(v[1]==mint for v in self.pending.values()): return None
        if not (int(1.5*SOL)<=m.rq<=25*SOL): return None
        if slot-m.created>3000: return None
        pr=m.price()
        if pr<=0 or m.first<=0 or pr>3.5*m.first: return None
        p75=self.price_ago(m,slot,75); p25=self.price_ago(m,slot,25)
        if p75<=0 or p25<=0: return None
        r75=pr/p75-1.0; r25=pr/p25-1.0
        if not (0.15<=r75<=0.80): return None
        if not (0.05<=r25<=0.60): return None
        buy,sell,nb,tr,top,cs=self.flow_stats(m,slot,75)
        min_buy=int(0.6*SOL) if breadth else SOL
        ratio=2.5 if breadth else 3.0
        if buy<min_buy: return None
        if buy<ratio*max(sell,1): return None
        if nb<8 or tr<12: return None
        if top>0.5*buy: return None
        if cs: return None
        cap=m.rq*100//10000
        if cap<MIN_RT: return None
        net=(buy-sell)/SOL
        score=math.log1p(max(net,0.0))+2.0*min(r75,1.0)+0.15*nb
        need=1.2 if breadth else (2.2 if self.total_entries>=70 else 1.6)
        if score<need: return None
        if m.entries>=2: return None
        if m.entries>0:
            if slot-m.last_exit_slot<300: return None
            if m.last_exit_price>0 and pr<1.15*m.last_exit_price: return None
        return (score,cap)
    def handle(self,msg):
        t=msg.get("type")
        if t=="hello":
            cap=msg.get("capital") or {}
            self.cash=I(cap.get("lamports"),10*SOL)
            caps=msg.get("caps") or {}
            self.max_open=I(caps.get("max_open_positions"),5) or 5
            fees=msg.get("fees") or {}
            self.tx=I(fees.get("base_lamports"))+I(fees.get("priority_lamports"))
            if self.tx==0:
                self.tx=I(fees.get("base"))+I(fees.get("priority"))
            self.peak_eq=float(self.cash)
            return None
        if t=="done": return "done"
        if t!="batch": return None
        seq=msg.get("seq"); slot=I(msg.get("slot"))
        if self.start_slot is None: self.start_slot=slot
        touched=set()
        try:
            for f in msg.get("fills") or []:
                cid=f.get("client_id")
                if cid in self.pending: del self.pending[cid]
            acct=msg.get("account") or {}
            if "cash_lamports" in acct: self.cash=I(acct.get("cash_lamports"),self.cash)
            newpos={}
            for p in acct.get("positions") or []:
                mint=p.get("mint"); amt=I(p.get("token_amount")); cost=I(p.get("cost_lamports"))
                if mint and amt>0: newpos[mint]=[amt,cost]
            # detect full exits for round-trip counting
            for mint,p in list(self.pos.items()):
                if mint not in newpos:
                    m=self.mints.get(mint)
                    cost=p[1]
                    if cost>=MIN_RT: self.round_trips+=1
                    if m:
                        m.last_exit_slot=slot; m.last_exit_price=m.price()
                        m.since=None; m.peak_entry=0.0
                        m.p18=m.p30=m.h50=m.h68=False
            for mint in newpos:
                if mint not in self.pos:
                    m=self.get(mint,slot)
                    if m.since is None: m.since=slot; m.peak_entry=m.price()
            self.pos=newpos
            for ev in msg.get("events") or []:
                kind=ev.get("event") or ev.get("kind") or ev.get("type")
                mint=ev.get("mint")
                if not mint: continue
                touched.add(mint)
                eslot=I(ev.get("slot"),slot)
                m=self.get(mint,eslot,ev.get("creator") or "")
                if kind=="CreateEvent":
                    m.created=eslot; m.creator=ev.get("creator") or m.creator
                    m.vq=I(ev.get("virtual_quote_reserves"),m.vq)
                    m.vt=I(ev.get("virtual_token_reserves"),m.vt)
                    m.rq=0; m.last_trade=eslot
                    pr=m.price()
                    if pr>0 and m.first==0: m.first=pr; m.peak=pr
                elif kind=="TradeEvent":
                    m.vq=I(ev.get("virtual_quote_reserves"),m.vq)
                    m.vt=I(ev.get("virtual_token_reserves"),m.vt)
                    m.rq=I(ev.get("real_quote_reserves"),m.rq)
                    if ev.get("creator"): m.creator=ev.get("creator")
                    m.last_trade=eslot
                    amt=I(ev.get("quote_amount"))
                    m.flow.append((eslot,bool(ev.get("is_buy")),amt,ev.get("user") or ""))
                    while m.flow and eslot-m.flow[0][0]>200: m.flow.popleft()
                    pr=m.price()
                    if pr>0:
                        if m.first==0: m.first=pr
                        if pr>m.peak: m.peak=pr
                elif kind=="CompleteEvent":
                    m.complete=True
                pr=m.price()
                if pr>0:
                    if not m.hist or eslot-m.hist[-1][0]>=5:
                        m.hist.append((eslot,pr))
                    elif eslot==m.hist[-1][0]:
                        m.hist[-1]=(eslot,pr)
            for mk in msg.get("marks") or []:
                mint=mk.get("mint")
                if not mint: continue
                touched.add(mint)
                m=self.get(mint,slot)
                if "virtual_quote_reserves" in mk: m.vq=I(mk.get("virtual_quote_reserves"),m.vq)
                if "virtual_token_reserves" in mk: m.vt=I(mk.get("virtual_token_reserves"),m.vt)
                if "real_quote_reserves" in mk: m.rq=I(mk.get("real_quote_reserves"),m.rq)
                pr=m.price()
                if pr>0:
                    if m.first==0: m.first=pr
                    if pr>m.peak: m.peak=pr
                    if not m.hist or slot-m.hist[-1][0]>=5: m.hist.append((slot,pr))
            # prune
            for mint in list(self.mints.keys()):
                m=self.mints[mint]
                if mint not in self.pos and slot-m.last_trade>8000:
                    del self.mints[mint]
            orders=self.decide(slot,touched)
        except Exception:
            orders=[]
        return {"type":"reply","seq":seq,"orders":orders[:16]}
    def decide(self,slot,touched):
        orders=[]; eq=self.equity()
        if eq>self.peak_eq: self.peak_eq=eq
        dd=1.0-eq/self.peak_eq if self.peak_eq>0 else 0.0
        elapsed=slot-(self.start_slot or slot)
        breadth=(elapsed>20000 and self.round_trips<25)
        scale=1.0
        if eq<6*SOL: scale=0.25
        elif eq<8*SOL: scale=0.5
        pending_mints=set(v[1] for v in self.pending.values())
        # exits first
        for mint in list(self.pos.keys()):
            if len(orders)>=16: break
            if mint in pending_mints: continue
            m=self.mints.get(mint)
            if not m or m.complete: continue
            amt,cost=self.pos[mint]; pr=m.price()
            if pr<=0 or amt<=0: continue
            avg=cost/amt if amt else 0
            if avg<=0: continue
            if pr>m.peak_entry: m.peak_entry=pr
            peak=m.peak_entry or pr
            buy30,sell30,_,_,_,_=self.flow_stats(m,slot,30)
            full=False; frac=0.0
            if pr<=0.88*avg: full=True
            elif peak>=1.4*avg and pr<=(0.85 if peak>=2.5*avg else 0.82)*peak: full=True
            elif sell30>1.5*max(buy30,1) and pr<0.92*peak: full=True
            elif slot-m.last_trade>=120: full=True
            elif m.since is not None and slot-m.since>700 and pr<1.10*avg: full=True
            if not full:
                if not m.h68 and m.rq>=68*SOL: frac=0.4; m.h68=True
                elif not m.h50 and m.rq>=50*SOL: frac=0.4; m.h50=True
                elif not m.p30 and pr>=3.0*avg: frac=0.3; m.p30=True
                elif not m.p18 and pr>=1.8*avg: frac=0.3; m.p18=True
            if full or frac>0:
                sell_amt=amt if full else max(1,int(amt*frac))
                cid=self.oid()
                orders.append({"side":"sell","client_id":cid,"mint":mint,"token_amount":str(sell_amt),"max_slippage_bps":3000})
                self.pending[cid]=("sell",mint,0)
                pending_mints.add(mint)
        # candidate scan for rotation / entry
        cands=[]
        for mint in touched:
            m=self.mints.get(mint)
            if not m: continue
            c=self.candidate(mint,m,slot,eq,breadth)
            if c: cands.append((c[0],mint,c[1]))
        cands.sort(key=lambda c: (-c[0], c[1]))
        # rotation
        if len(self.committed())>=self.max_open and cands and cands[0][0]>=2.2 and len(orders)<16:
            weakest=None; worst=0.0
            for mint,p in self.pos.items():
                if mint in pending_mints: continue
                m=self.mints.get(mint)
                if not m or m.complete or m.price()<=0 or p[0]<=0: continue
                avg=p[1]/p[0]; gain=m.price()/avg-1.0
                if gain<worst: worst=gain; weakest=mint
            if weakest and worst<=-0.06:
                amt=self.pos[weakest][0]; cid=self.oid()
                orders.append({"side":"sell","client_id":cid,"mint":weakest,"token_amount":str(amt),"max_slippage_bps":3000})
                self.pending[cid]=("sell",weakest,0); pending_mints.add(weakest)
        # adds
        spendable=self.free_cash()-int(0.30*eq)
        for mint in list(self.pos.keys()):
            if len(orders)>=16: break
            if mint in pending_mints or mint not in touched: continue
            m=self.mints.get(mint)
            if not m or m.complete: continue
            amt,cost=self.pos[mint]; pr=m.price()
            if pr<=0 or amt<=0: continue
            avg=cost/amt
            if slot-max(m.last_add,m.since or slot)<25: continue
            if pr<1.25*avg: continue
            if dd>0.35 and pr<=1.5*avg: continue
            peak=m.peak_entry or pr
            if pr<0.95*peak: continue
            buy30,sell30,_,_,_,_=self.flow_stats(m,slot,30)
            if buy30<=sell30: continue
            target=0.30*eq if (pr>2.0*avg and m.rq>25*SOL) else 0.12*eq
            if cost>=target: continue
            cap=m.rq*100//10000
            size=int(min(cap,0.03*eq*scale,target-cost,spendable))
            if size<MIN_RT: continue
            cid=self.oid()
            orders.append({"side":"buy","client_id":cid,"mint":mint,"quote_lamports":str(size),"max_slippage_bps":1500})
            self.pending[cid]=("buy",mint,size); pending_mints.add(mint)
            m.last_add=slot; spendable-=size+self.tx
        # entries: at most one
        if cands and len(orders)<16 and len(self.committed())<self.max_open:
            if dd<=0.35 or breadth:
                score,mint,cap=cands[0]
                m=self.mints[mint]
                spendable=self.free_cash()-int(0.30*eq)
                probe=int(min(cap,int(0.06*SOL*scale) if scale<1 else int(0.06*SOL),int(0.012*eq*scale) if scale<1 else int(0.012*eq)))
                # equity scaling already in probe via scale on caps; ensure min
                if probe<MIN_RT and cap>=MIN_RT and spendable>=MIN_RT:
                    probe=MIN_RT
                if probe>=MIN_RT and probe<=spendable and probe<=cap:
                    cid=self.oid()
                    orders.append({"side":"buy","client_id":cid,"mint":mint,"quote_lamports":str(probe),"max_slippage_bps":1500})
                    self.pending[cid]=("buy",mint,probe)
                    m.entries+=1; self.total_entries+=1; m.last_add=slot
                    m.p18=m.p30=m.h50=m.h68=False
        return orders

def main():
    bot=Bot()
    for line in sys.stdin:
        line=line.strip()
        if not line: continue
        try: msg=json.loads(line)
        except Exception: continue
        try: out=bot.handle(msg)
        except Exception:
            if msg.get("type")=="batch":
                out={"type":"reply","seq":msg.get("seq"),"orders":[]}
            else: out=None
        if out=="done": break
        if out is not None:
            sys.stdout.write(json.dumps(out,separators=(",",":"))+"\n"); sys.stdout.flush()

if __name__=="__main__":
    main()
