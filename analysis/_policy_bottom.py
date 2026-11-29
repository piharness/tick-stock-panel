"""政策底案例：单日暴力反弹之后，20/60 日怎么走；以及融资保证金下调的两个先例。"""
from __future__ import annotations
import glob, json
from pathlib import Path
import pandas as pd, numpy as np, polars as pl

ROOT=Path(__file__).resolve().parents[1]; DATA=ROOT/"data"

def idx(sym="000300.SH"):
    full=pl.read_parquet(DATA/"backfill_20261117"/"index_daily_full.parquet",
        columns=["symbol","date","open","high","low","close"])
    files=sorted(glob.glob(str(DATA/"kline_index_daily"/"date=*"/"part.parquet")))
    live=pl.scan_parquet(files,extra_columns="ignore").select(
        ["symbol","date","open","high","low","close"]).collect()
    live=live.filter(pl.col("date")>full["date"].max())
    d=pl.concat([full,live],how="vertical_relaxed").filter(pl.col("symbol")==sym).to_pandas()
    d["date"]=pd.to_datetime(d["date"])
    return d.sort_values("date").set_index("date")[["open","high","low","close"]].dropna()

def report(s, date, label, out):
    if pd.Timestamp(date) not in s.index:
        # 用之后第一个交易日
        date = s.index[s.index>=pd.Timestamp(date)][0]
    i=s.index.get_loc(pd.Timestamp(date))
    c0=s["close"].iloc[i]
    def f(k):
        j=min(i+k,len(s)-1)
        return round(float(s["close"].iloc[j]/c0-1)*100,2)
    seg=s.iloc[i:min(i+61,len(s))]
    mdd=round(float((seg["close"]/seg["close"].cummax()-1).min())*100,2)
    lo=round(float(seg["low"].min()/c0-1)*100,2)
    out.append({"date":str(pd.Timestamp(date).date()),"label":label,
        "d0":round(float(s["close"].iloc[i]/s["close"].iloc[i-1]-1)*100,2),
        "f1":f(1),"f3":f(3),"f5":f(5),"f10":f(10),"f20":f(20),"f60":f(60),
        "mdd60":mdd,"min60":lo})

def main():
    s=idx(); out=[]
    cases=[("2008-09-19","印花税单边+汇金增持"),("2008-09-22","汇金/央企增持续"),
           ("2015-07-09","证金救市"),("2018-10-19","金融委喊话"),
           ("2023-09-11","融资保证金100->80落地"),("2023-08-28","印花税减半"),
           ("2024-02-06","汇金扩大增持"),("2024-09-24","政策组合拳"),("2024-09-26","政治局会议"),
           ("2026-04-08",""),("2026-07-21","")]
    for d,l in cases: report(s,d,l,out)
    for r in out: print(r)
    json.dump(out,open(ROOT/"analysis"/"_policy_bottom.json","w",encoding="utf-8"),ensure_ascii=False,indent=1)

if __name__=="__main__": main()
