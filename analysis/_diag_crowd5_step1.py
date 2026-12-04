# -*- coding: utf-8 -*-
"""烂板未来5日超额收益：构建数据 + 拥挤度能否预测"""
from __future__ import annotations

import glob
import os

import duckdb
import numpy as np
import pandas as pd

con = duckdb.connect()
con.execute("SET threads=3")

# 日K（前复权）2025-11 之后
day_dirs = sorted(d for d in glob.glob("data/kline_daily_enriched/date=*") if os.path.isdir(d) and d.split("=")[-1] >= "2025-10-01")
day_glob = [f"{d}/*.parquet" for d in day_dirs]
con.execute(f"""
CREATE OR REPLACE TABLE kd AS
SELECT symbol, date::DATE AS d, open, close, high, low
FROM read_parquet({day_glob!r})
""")
con.execute("""
CREATE OR REPLACE TABLE cal AS SELECT DISTINCT d FROM kd ORDER BY d
""")
con.execute("""
CREATE OR REPLACE TABLE fwd AS
SELECT symbol, d,
  lead(open, 1)  OVER (PARTITION BY symbol ORDER BY d) AS o1,
  lead(close, 1) OVER (PARTITION BY symbol ORDER BY d) AS c1,
  lead(close, 6) OVER (PARTITION BY symbol ORDER BY d) AS c6,
  lead(d, 1)     OVER (PARTITION BY symbol ORDER BY d) AS d1,
  lead(d, 6)     OVER (PARTITION BY symbol ORDER BY d) AS d6
FROM kd
""")
# 市场基准：每日 close->close 的 5 日收益中位
con.execute("""
CREATE OR REPLACE TABLE mkt AS
SELECT d, median(c6/c1 - 1) AS mkt5
FROM fwd WHERE c6 IS NOT NULL GROUP BY 1
""")

r = pd.read_parquet(".pytest_tmp/rotten/crowd.parquet")
r["d"] = pd.to_datetime(r.d)
dropcols = [c for c in ["d1", "d2", "d6", "d_lead", "d_lead2", "o1", "c1", "c2", "o2",
                        "c935_1", "c935_2", "c1500_2", "c6"] if c in r.columns]
r = r.drop(columns=dropcols)
fw = con.execute("SELECT * FROM fwd").df()
for c in ["d", "d1", "d6"]:
    fw[c] = pd.to_datetime(fw[c])
mk = con.execute("SELECT * FROM mkt").df()
mk["d"] = pd.to_datetime(mk.d)

r = r.merge(fw[["symbol", "d", "o1", "c1", "c6", "d1", "d6"]], on=["symbol", "d"], how="left")
r = r.merge(mk, on="d", how="left")

# 日历校验：d1 必须是下一个交易日，d6 是第 6 个交易日
cal = con.execute("SELECT d FROM cal").df()
cal["d"] = pd.to_datetime(cal.d)
cal = cal.sort_values("d").reset_index(drop=True)
cal["d1_"] = cal.d.shift(-1)
cal["d6_"] = cal.d.shift(-6)
r = r.merge(cal, on="d", how="left")
bad1 = (r.d1.notna()) & (r.d1 != r.d1_)
bad6 = (r.d6.notna()) & (r.d6 != r.d6_)
print("d1 错位 %d, d6 错位 %d" % (bad1.sum(), bad6.sum()))
r.loc[bad1, ["o1", "c1", "d1"]] = np.nan
r.loc[bad6, ["c6", "d6"]] = np.nan

r["ret5"] = r.c6 / r.o1 - 1                      # T+1 开盘买 -> T+6 收盘卖
r["ret5c"] = r.c6 / r.c1 - 1                     # T+1 收盘买 -> T+6 收盘卖
r["ex5"] = r.ret5 - r.mkt5                        # 超额
r["ex5c"] = r.ret5c - r.mkt5
print("有 5 日收益样本", r.ret5.notna().sum(), "/", len(r))
print("ret5 均值 %.2f%% 中位 %.2f%% | 超额 ex5 均值 %.2f%% 中位 %.2f%%" %
      (r.ret5.mean() * 100, r.ret5.median() * 100, r.ex5.mean() * 100, r.ex5.median() * 100))

r.to_parquet(".pytest_tmp/rotten/crowd5.parquet", index=False)

# ---- 拥挤度能否预测 5 日超额 ----
r["cq"] = pd.qcut(r.turn_open, 5, labels=["Q1最冷", "Q2", "Q3", "Q4", "Q5最挤"])
print("\n=== A. 拥挤度(次日首5min换手)五分位 -> 5日超额 ===")
t = r.groupby("cq", observed=True).agg(
    n=("ex5", "size"),
    turn=("turn_open", "median"),
    ex5=("ex5", lambda s: s.mean() * 100),
    ex5_med=("ex5", lambda s: s.median() * 100),
    win=("ex5", lambda s: (s > 0).mean() * 100),
    ret5=("ret5", lambda s: s.mean() * 100),
).round(2)
t.columns = ["n", "首5min换手", "5日超额", "5日超额中位", "胜率", "5日绝对"]
print(t.to_string())
print("\n拥挤度 与 5日超额 相关 %.3f | 与 5日绝对收益 %.3f" % (r.turn_open.corr(r.ex5), r.turn_open.corr(r.ret5)))
