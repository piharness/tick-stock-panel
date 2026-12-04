# -*- coding: utf-8 -*-
"""第三步：5 分钟微观结构 —— 开盘瞬间是否被抢、可承接资金多大"""
from __future__ import annotations

import glob
import os

import duckdb
import pandas as pd

con = duckdb.connect()
con.execute("SET threads=3")
os.makedirs(".pytest_tmp/rotten", exist_ok=True)

dirs = sorted(d for d in glob.glob("data/kline_5min/date=*") if os.path.isdir(d) and d.split("=")[-1] >= "2025-11-19")
files = [f"{d}/*.parquet" for d in dirs]
print("5min 天数", len(files))

con.execute(f"""
CREATE OR REPLACE TABLE m5 AS
SELECT symbol,
  date::DATE AS d,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN open END) AS o935,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN close END) AS c935,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN amount END) AS a935,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN volume END) AS v935,
  max(CASE WHEN strftime(datetime,'%H:%M')='10:00' THEN close END) AS c1000,
  max(CASE WHEN strftime(datetime,'%H:%M')='10:00' THEN amount END) AS a1000,
  max(CASE WHEN strftime(datetime,'%H:%M')='15:00' THEN close END) AS c1500,
  sum(amount) AS amt_day
FROM read_parquet({files!r})
GROUP BY 1,2
""")


df = pd.read_parquet(".pytest_tmp/rotten/samples3.parquet")
df["d"] = pd.to_datetime(df["d"])
con.register("smp", df[["symbol", "d", "gap", "t0", "t0_high", "t0_dd", "is_rotten", "is_hard", "opens", "o1", "c1", "c0", "amt1", "float_mcap"]])

# 次日日期 = d 的下一个交易日；直接用 samples 里的 d1 不可用，重算
con.execute("CREATE OR REPLACE TABLE cal AS SELECT DISTINCT d FROM m5 ORDER BY d")
con.execute("CREATE OR REPLACE TABLE cal2 AS SELECT d, lead(d) OVER (ORDER BY d) AS d1 FROM cal")
con.execute("""
CREATE OR REPLACE TABLE x AS
SELECT s.*, m.d1,
  m5.o935, m5.c935, m5.a935, m5.v935, m5.c1000, m5.a1000, m5.c1500, m5.amt_day
FROM smp s
JOIN cal2 m ON m.d = s.d
LEFT JOIN m5 ON m5.symbol = s.symbol AND m5.d = m.d1
""")
x = con.execute("SELECT * FROM x").df()
print("匹配率", round(x.o935.notna().mean() * 100, 1), "%", x.shape)

x["r_935"] = x.c935 / x.o1 - 1          # 开盘 5 分钟涨幅
x["r_935_1000"] = x.c1000 / x.c935 - 1  # 9:35 -> 10:00
x["r_open_close"] = x.c1500 / x.o1 - 1
x["amt_share"] = x.a935 / x.amt_day     # 首 5 分钟成交额占全天
x["open_amt_yi"] = x.a935 / 1e8
x["ym"] = x.d.dt.to_period("M").astype(str)

r = x[x.is_rotten & x.o935.notna()].copy()
h = x[x.is_hard & x.o935.notna()].copy()

print("\n=== 烂板次日开盘 5 分钟（n=%d）===" % len(r))
print(r[["r_935", "r_935_1000", "r_open_close", "amt_share", "open_amt_yi", "gap"]]
      .describe(percentiles=[0.25, 0.5, 0.75]).mul([100, 100, 100, 100, 1, 100]).round(2).to_string())

print("\n=== 硬板对照 ===")
print(h[["r_935", "r_935_1000", "amt_share", "open_amt_yi"]].describe(percentiles=[0.25, 0.5, 0.75]).mul([100, 100, 100, 1]).round(2).to_string())

print("\n=== 低开烂板（gap<=-1%）的开盘微观结构 ===")
lo = r[r.gap <= -0.01]
print(lo[["gap", "r_935", "r_935_1000", "r_open_close", "amt_share", "open_amt_yi"]]
      .describe(percentiles=[0.25, 0.5, 0.75]).mul([100, 100, 100, 100, 100, 1]).round(2).to_string())
print("低开烂板 9:35 已收复昨收的比例: %.1f%%" % ((r.c935 / r.c0 - 1 > 0)[r.gap <= -0.01].mean() * 100))

print("\n=== 拥挤度时间序列：烂板首 5 分钟 ===")
ts = r.groupby("ym").agg(
    n=("r_935", "size"),
    gap_med=("gap", lambda s: s.median() * 100),
    r935_med=("r_935", lambda s: s.median() * 100),
    r935_mean=("r_935", lambda s: s.mean() * 100),
    share_med=("amt_share", lambda s: s.median() * 100),
    oamt_med=("open_amt_yi", "median"),
    oc_med=("r_open_close", lambda s: s.median() * 100),
).round(2)
print(ts.to_string())

x.to_parquet(".pytest_tmp/rotten/micro.parquet", index=False)
