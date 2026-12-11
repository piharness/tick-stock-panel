"""Is the 'expectancy ~ 0 in this state' conclusion robust to how the state is defined?"""
from __future__ import annotations
import itertools, json
from pathlib import Path
import numpy as np, pandas as pd

ROOT=Path(__file__).resolve().parents[1]; IDX=ROOT/"data"/".scratch"/"analog"/"idx"
COST,TGT,H=0.0002,0.012,20
def load(s):
    d=pd.read_parquet(IDX/f"{s}.parquet"); d["date"]=pd.to_datetime(d["date"])
    return d.sort_values("date").reset_index(drop=True)
def stats(close,high,mask):
    rs=[];hit=0
    for i in np.flatnonzero(mask):
        if i+H>=len(close): continue
        b=close[i];ok=False
        for j in range(i+1,i+H+1):
            if high[j]>=b*(1+TGT): ok=True;break
        rs.append((TGT-COST) if ok else (close[i+H]/b-1-COST)); hit+=ok
    a=np.array(rs); return len(a), float(hit/max(len(a),1)), float(a.mean()) if len(a) else float("nan")

bench=load("000300.SH"); c=bench["close"]; r=c.pct_change()
dd=c/c.rolling(250,min_periods=120).max()-1; ma60=c/c.rolling(60).mean()-1
vp=(r.rolling(20).std()*np.sqrt(252)).rolling(750,min_periods=250).rank(pct=True)
base=(ma60<0).fillna(False).values
rows=[]
for (lo,hi),vt in itertools.product([(-0.32,-0.12),(-0.40,-0.10),(-0.25,-0.15),(-0.50,-0.05)],[0.5,0.6,0.7]):
    m=(dd.between(lo,hi)&base&(vp>vt)).fillna(False).values
    px=load("000819.SH")
    out={"dd":f"[{lo:.0%},{hi:.0%}]","volpct":vt,"days":int(m.sum())}
    for s,n in {"000300.SH":"hs300","399998.SZ":"coal","000819.SH":"metal"}.items():
        p=load(s); mm=pd.DataFrame({"date":bench["date"]}).merge(p,on="date",how="left")
        cc=np.nan_to_num(mm["close"].values); hh=np.nan_to_num(mm["high"].values); ok=~np.isnan(mm["close"].values)
        n_,p_,mu=stats(cc,hh,ok&m); out[n]={"n":n_,"clear":round(p_,2),"mean":round(mu,4)}
    rows.append(out)
for o in rows:
    print(f"dd{o['dd']:14s} volpct>{o['volpct']:.1f} days={o['days']:4d} | "
          f"hs300 n={o['hs300']['n']:4d} clear={o['hs300']['clear']:.2f} mean={o['hs300']['mean']:+.2%} | "
          f"coal {o['coal']['mean']:+.2%} | metal {o['metal']['mean']:+.2%}")
