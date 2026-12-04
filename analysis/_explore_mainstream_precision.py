# -*- coding: utf-8 -*-
"""探索：「最大众/跟随大盘最紧密」方向下，如何提高再次涨停精度。

不再刻意限冷静，改为在「主流/大众/高关注」方向上找正相关涨停率的精度因子：
  代理 = 流通市值、股东户数(大众度)、机构占比(主流度)、全天成交额(关注度)、
         与大盘的 60 日相关系数(跟随紧密)。
对照：连板数/首5min涨幅/自由流通换手(拥挤三因子，已知强正相关)。
"""
from __future__ import annotations

import glob
import math
import os

import duckdb
import numpy as np
import pandas as pd

con = duckdb.connect()
con.execute("SET threads=3")

# ---- 再次涨停 flag ----
cal = sorted(pd.to_datetime([d.split("=")[-1] for d in glob.glob("data/kline_daily_enriched/date=*")
                             if os.path.isdir(d) and d.split("=")[-1] >= "2025-11-01"]))
cal = pd.DataFrame({"d": cal}).sort_values("d").reset_index(drop=True)
cal["i"] = np.arange(len(cal))
di = dict(zip(cal.d.astype(str), cal.i))

con.execute("""
CREATE OR REPLACE TABLE lu AS
SELECT strptime(regexp_extract(filename,'date=([0-9-]+)',1),'%Y-%m-%d')::DATE d, symbol
FROM read_parquet('data/limit_up_pool/date=*.parquet', filename=true)
""")
lu = con.execute("SELECT DISTINCT symbol, d FROM lu").df()
lu["d"] = pd.to_datetime(lu.d)
lu_set = set(zip(lu.symbol, lu.d.astype(str)))

r = pd.read_parquet(".pytest_tmp/rotten/crowd5d.parquet")
r["d"] = pd.to_datetime(r.d)

def rl(s, t):
    i0 = di.get(t)
    if i0 is None:
        return np.nan
    for k in range(1, 7):
        if i0 + k >= len(cal):
            return np.nan
        if (s, cal.d.iloc[i0 + k].strftime("%Y-%m-%d")) in lu_set:
            return True
    return False

r["rl"] = [rl(s, t) for s, t in zip(r.symbol, r.d.astype(str))]
r = r[r.rl.notna()].copy()
print("烂板样本", len(r), "| 再次涨停率", round(r.rl.mean() * 100, 2), "%")

# ---- 市场相关性（60 日）----
con.execute("""
CREATE OR REPLACE TABLE kd AS
SELECT symbol, date::DATE d, close
FROM read_parquet('data/kline_daily_enriched/date=*/*.parquet')
""")
con.execute("""
CREATE OR REPLACE TABLE ret AS
SELECT symbol, d, close / lag(close) OVER (PARTITION BY symbol ORDER BY d) - 1 AS r
FROM kd
""")
con.execute("""
CREATE OR REPLACE TABLE mkt AS
SELECT d, median(r) AS m FROM ret WHERE r IS NOT NULL GROUP BY d
""")
ret = con.execute("SELECT * FROM ret WHERE r IS NOT NULL").df()
mkt = con.execute("SELECT * FROM mkt").df()
ret["d"] = pd.to_datetime(ret.d)
mkt["d"] = pd.to_datetime(mkt.d)
df = ret.merge(mkt, on="d", how="inner")
df = df.sort_values(["symbol", "d"]).reset_index(drop=True)

# 60 日滚动相关性（每只股票在事件日 T 之前的历史）
corr_list = []
for sym, g in df.groupby("symbol", sort=False):
    c = g["r"].rolling(60, min_periods=20).corr(g["m"])
    corr_list.append(c)
df["beta60"] = pd.concat(corr_list)
df = df.dropna(subset=["beta60"])

r2 = r.merge(df[["symbol", "d", "beta60"]], on=["symbol", "d"], how="left")
print("beta60 匹配", r2.beta60.notna().sum(), "/", len(r2))

# ---- 代理构造 ----
r2["ln_holder"] = np.log(r2.HOLDER_NUM)
r2["amt_day"] = r2.a935 / r2.amt_share / 1e8   # 全天成交额(亿)

print("\n=== 各代理与『再次涨停』的关系（全部烂板内）===")
def buckets(s, col, bins, labels, lab=None):
    s = s[s[col].notna()].copy()
    s["_b"] = pd.cut(s[col], bins, labels=labels)
    t = s.groupby("_b", observed=True).agg(n=("rl", "size"), p=("rl", lambda x: x.mean() * 100)).round(2)
    print(f"\n-- {lab or col} --")
    print(t.to_string())

buckets(r2, "mcap_yi", [0, 40, 80, 150, 300, 10000], ["<40亿", "40-80", "80-150", "150-300", ">300亿"], "流通市值")
buckets(r2, "ln_holder", [8, 10, 10.7, 11.3, 12, 14], ["<3万", "3-4.4万", "4.4-8万", "8-16万", ">16万"], "股东户数(log)")
buckets(r2, "org_ratio", [0, 15, 30, 50, 70, 100], ["<15%", "15-30%", "30-50%", "50-70%", ">70%"], "机构占比(top10内)")
buckets(r2, "amt_day", [0, 5, 10, 20, 40, 1000], ["<5亿", "5-10亿", "10-20亿", "20-40亿", ">40亿"], "全天成交额")
buckets(r2, "beta60", [-1, 0.2, 0.4, 0.6, 0.8, 1], ["<0.2", "0.2-0.4", "0.4-0.6", "0.6-0.8", ">0.8"], "60日大盘相关系数")
buckets(r2, "float_ratio", [0, 0.7, 0.9, 1.0, 1.01], ["<70%", "70-90%", "90-100%", "100%"], "流通比例")

print("\n=== 对照：拥挤三因子（已知强正相关）===")
buckets(r2, "boards", [0, 1, 2, 3, 30], ["首板", "2板", "3板", "4板+"], "连板数")
buckets(r2, "r_935", [0, 0.02, 0.05, 0.08, 2], ["<2%", "2-5%", "5-8%", ">8%"], "首5min涨幅")
buckets(r2, "turn_free", [0, 3, 8, 15, 100], ["<3%", "3-8%", "8-15%", ">15%"], "自由流通换手")

# ---- 相关（点双列）----
print("\n=== 点双列相关(与再次涨停) ===")
for c in ["mcap_yi", "ln_holder", "org_ratio", "amt_day", "beta60", "float_ratio",
          "boards", "r_935", "turn_free", "turn_prev", "seal_pct", "top10_ratio", "gap"]:
    s = r2[[c, "rl"]].dropna()
    if len(s) > 100 and s[c].nunique() > 2:
        print(f"  {c:<14} corr = {s[c].corr(s.rl):+.3f}")
