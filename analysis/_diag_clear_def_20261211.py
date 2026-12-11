"""How much of the clearance rate is the daily-high assumption?

The whole identity hinges on p. The doc already flags "clear on daily high" as optimistic.
Quantify: clear on high vs clear on close (i.e. you can only sell if the *close* is at
least the target - much closer to a limit order that must survive to the bell).
"""
from __future__ import annotations
import json
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "analog" / "clear_def_20261211.json"
COST, TGT = 0.0002, 0.012
CARRIERS = {"000300.SH":"沪深300","000905.SH":"中证500","000819.SH":"有色","399998.SZ":"煤炭","000688.SH":"科创50"}

def load(s):
    d = pd.read_parquet(IDX/f"{s}.parquet"); d["date"]=pd.to_datetime(d["date"])
    return d.sort_values("date").reset_index(drop=True)

def run(close, high, mask, hz, use_high):
    rs=[]; hit=[]
    for i in np.flatnonzero(mask):
        if i+hz>=len(close): continue
        b=close[i]; ok=False
        for j in range(i+1,i+hz+1):
            ref = high[j] if use_high else close[j]
            if ref >= b*(1+TGT): ok=True; break
        rs.append((TGT-COST) if ok else (close[i+hz]/b-1-COST)); hit.append(ok)
    a=np.array(rs)
    return {"n":len(a),"clear":float(np.mean(hit)),"mean":float(a.mean()),"p10":float(np.percentile(a,10))}

bench=load("000300.SH"); c=bench["close"]; r=c.pct_change()
dd=c/c.rolling(250,min_periods=120).max()-1; ma60=c/c.rolling(60).mean()-1
vp=(r.rolling(20).std()*np.sqrt(252)).rolling(750,min_periods=250).rank(pct=True)
state=(dd.between(-0.32,-0.12)&(ma60<0)&(vp>0.60)).fillna(False).values
res={}
for s,n in CARRIERS.items():
    px=load(s); m=pd.DataFrame({"date":bench["date"]}).merge(px,on="date",how="left")
    cc,hh=np.nan_to_num(m["close"].values),np.nan_to_num(m["high"].values); ok=~np.isnan(m["close"].values)
    res[n]={}
    for hz in (20,40):
        for uh in (True,False):
            st=run(cc,hh,ok&state,hz,uh); al=run(cc,hh,ok,hz,uh)
            res[n][f"h{hz}_{'high' if uh else 'close'}"]={"state":st,"all":al}
    k1,k2=f"h20_high",f"h20_close"
    print(f"{n:8s} H20 state: high clear={res[n][k1]['state']['clear']:.2f} mean={res[n][k1]['state']['mean']:+.2%} | "
          f"close clear={res[n][k2]['state']['clear']:.2f} mean={res[n][k2]['state']['mean']:+.2%}")
    k3,k4=f"h40_high",f"h40_close"
    print(f"{'':8s} H40 state: high clear={res[n][k3]['state']['clear']:.2f} mean={res[n][k3]['state']['mean']:+.2%} | "
          f"close clear={res[n][k4]['state']['clear']:.2f} mean={res[n][k4]['state']['mean']:+.2%}")
OUT.write_text(json.dumps(res,ensure_ascii=False,indent=2),encoding="utf-8"); print("wrote",OUT)
