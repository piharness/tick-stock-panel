"""A/B: the doc's rule vs the optimised rule, same accounting, same data."""
from __future__ import annotations
import json
from pathlib import Path
import duckdb, numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "mm5" / "ab_v3.json"
FEE = 0.0002
ETFS = {"512400.SH":"有色","515220.SH":"煤炭","510300.SH":"沪深300","510500.SH":"中证500",
        "159915.SZ":"创业板","588000.SH":"科创50","515450.SH":"红利低波","512200.SH":"地产"}

def er20(c):
    d=np.abs(np.diff(c,prepend=c[0])); s=pd.Series(d).rolling(20).sum().values
    out=np.where(s>0,np.abs(c-np.roll(c,20))/s,np.nan); out[:20]=np.nan; return out

def run(g, gs, k, N, stop, dedupe, gate, min_frac=0.40, slice_=0.20, max_lots=3):
    o,h,l,c=(g[x].values for x in ("open","high","low","close"))
    n=len(g); ref=pd.Series(c).rolling(20).median().shift(1).values; er=er20(c)
    px0=o[0]; shares,cash=1.0/px0,0.0; lots=[]; eq=np.ones(n); tr=[]; expo=[]
    for i in range(1,n):
        r=ref[i]
        if np.isnan(r):
            eq[i]=cash+shares*c[i]; expo.append(shares*c[i]/eq[i]); continue
        lvl=round(r*(1+gs),3)
        ok=(not gate) or (not np.isnan(er[i]) and er[i]<=0.45)
        dup=dedupe and any(abs(x[1]-lvl)/lvl<gs/2 for x in lots)
        if ok and h[i]>=lvl and not dup and len(lots)<max_lots and shares*c[i]-slice_>=min_frac:
            q=min(slice_/lvl, shares*0.999); shares-=q; cash+=q*lvl*(1-FEE); lots.append([q,lvl,i])
        keep=[]
        for q,sp,d0 in lots:
            if d0>=i: keep.append([q,sp,d0]); continue
            tp=round(sp*(1-k),3); st=round(sp*(1+stop),3) if stop else None
            fill=None
            if l[i]<=tp: fill=tp
            elif st and h[i]>=st: fill=st
            elif i-d0>=N: fill=c[i]
            if fill is None or q*fill>cash: keep.append([q,sp,d0]); continue
            cash-=q*fill*(1+FEE); shares+=q
            tr.append({"pnl":(sp-fill)/sp-2*FEE,"days":i-d0})
        lots=keep
        eq[i]=cash+shares*c[i]; expo.append(shares*c[i]/eq[i])
    s=pd.Series(eq,index=g["date"].values); t=pd.DataFrame(tr); e=float(np.mean(expo))
    return {"total":float(s.iloc[-1]-1),"ann":float(s.iloc[-1]**(250/n)-1),"mdd":float((s/s.cummax()-1).min()),
            "bh":float(c[-1]/px0-1),"trades":len(t),"per":float(t.pnl.mean()) if len(t) else 0.0,
            "days":float(t.days.median()) if len(t) else 0.0,"expo":e,"open":len(lots),
            "alpha_raw":float(s.iloc[-1]-1-(c[-1]/px0-1)),"alpha_exp":float((s.iloc[-1]-1)-e*(c[-1]/px0-1))}

con=duckdb.connect()
p=con.execute("select symbol,date,open,high,low,close from read_parquet('data/kline_etf_enriched/date=*/part.parquet',union_by_name=true) where symbol in ('512400.SH','515220.SH','510300.SH','510500.SH','159915.SZ','588000.SH','515450.SH','512200.SH') order by symbol,date").df()
p["date"]=pd.to_datetime(p["date"])
CFG={"V2_doc":dict(gs=0.015,k=0.010,N=20,stop=0.03,dedupe=False,gate=False),
     "V3_opt":dict(gs=0.012,k=0.012,N=60,stop=None,dedupe=True,gate=True)}
out={}
print(f"{'carrier':8s} {'cfg':7s} {'tr':>3s} {'per':>7s} {'days':>5s} {'ann':>8s} {'mdd':>7s} {'expo':>5s} {'a_raw':>7s} {'a_exp':>7s}")
for sym,name in ETFS.items():
    g=p[p.symbol==sym].reset_index(drop=True)
    if len(g)<120: continue
    out[name]={}
    for cn,cfg in CFG.items():
        r=run(g,**cfg); out[name][cn]=r
        print(f"{name:8s} {cn:7s} {r['trades']:3d} {r['per']:+7.2%} {r['days']:5.0f} {r['ann']:+8.1%} {r['mdd']:+7.1%} "
              f"{r['expo']:5.0%} {r['alpha_raw']:+7.1%} {r['alpha_exp']:+7.1%}")
OUT.write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding="utf-8"); print("\nwrote",OUT)
