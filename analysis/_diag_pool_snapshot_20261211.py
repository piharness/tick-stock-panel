"""Current (2026-12-10/11) snapshot of the ETF pool + index backdrop."""
from __future__ import annotations
import duckdb, pandas as pd, numpy as np

POOL = {"512400.SH":"有色","515220.SH":"煤炭","510300.SH":"沪深300","510500.SH":"中证500",
        "512200.SH":"地产","159819.SZ":"计算机","159915.SZ":"创业板","588000.SH":"科创50",
        "515450.SH":"红利低波","513310.SH":"中韩半导体","511260.SH":"十年国债"}
con=duckdb.connect()
e="read_parquet('data/kline_etf_enriched/date=*/part.parquet', union_by_name=true)"
d=con.execute(f"select symbol,date,close,high,low,amount from {e} where symbol in {tuple(POOL)} order by symbol,date").df()
d["date"]=pd.to_datetime(d["date"])
rows=[]
for s,n in POOL.items():
    g=d[d.symbol==s].reset_index(drop=True)
    if g.empty: rows.append({"name":n,"sym":s}); continue
    c=g["close"]
    rows.append({
        "name":n,"sym":s,"last":str(g['date'].iloc[-1].date()),"px":round(float(c.iloc[-1]),3),
        "dd250":round(float(c.iloc[-1]/c.tail(250).max()-1),3),
        "ma20":round(float(c.iloc[-1]/c.tail(20).mean()-1),3),
        "ma60":round(float(c.iloc[-1]/c.tail(60).mean()-1),3),
        "amp20":round(float((g['high']/g['low']-1).tail(20).median()),3),
        "amt_yi":round(float(g['amount'].tail(20).mean()/1e8),2),
        "amp60_share":round(float(((g['high']/g['low']-1)>0.015).tail(60).mean()),2),
    })
df=pd.DataFrame(rows)
print(df.to_string(index=False))

i="read_parquet('data/kline_index_enriched/date=*/part.parquet', union_by_name=true)"
ix=con.execute(f"select symbol,date,close from {i} order by symbol,date").df()
ix["date"]=pd.to_datetime(ix["date"])
print("\nindex backdrop (last bar):")
for s,n in {"000300.SH":"沪深300","000905.SH":"中证500","399006.SZ":"创业板","000688.SH":"科创50","000819.SH":"有色","399998.SZ":"煤炭"}.items():
    g=ix[ix.symbol==s]
    if g.empty: continue
    c=g["close"]
    print(f"  {n:8s} {str(g['date'].iloc[-1].date())} {c.iloc[-1]:9.1f}  dd250={c.iloc[-1]/c.tail(250).max()-1:+.1%}  ma60={c.iloc[-1]/c.tail(60).mean()-1:+.1%}  mom60={c.iloc[-1]/c.iloc[-61]-1:+.1%}")
