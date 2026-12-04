# -*- coding: utf-8 -*-
"""证伪研究：烂板次日开盘弱转强是否拥挤且不可买。

样本域：data/limit_up_pool (2025-11-19 ~ 2026-12-04, 254 交易日)
连接：kline_daily_enriched 日K（前复权）
输出：.pytest_tmp/rotten/*.parquet + 控制台统计
"""
from __future__ import annotations

import glob
import os

import duckdb
import pandas as pd

OUT = ".pytest_tmp/rotten"
os.makedirs(OUT, exist_ok=True)

con = duckdb.connect()
con.execute("SET threads=3")

lu_glob = "data/limit_up_pool/date=*.parquet"
day_dirs = sorted(
    d
    for d in glob.glob("data/kline_daily_enriched/date=*")
    if os.path.isdir(d) and d.split("=")[-1] >= "2025-10-01"
)
day_glob = [f"{d}/*.parquet" for d in day_dirs]

con.execute(f"""
CREATE OR REPLACE TABLE lu AS
SELECT
  strptime(regexp_extract(filename, 'date=([0-9-]+)', 1), '%Y-%m-%d')::DATE AS d,
  symbol, name, reason, first_seal, last_seal, opens, high_days, boards,
  limit_type, seal_amount, turnover_rate, float_mcap, change_pct, suc_rate
FROM read_parquet('{lu_glob}', filename=true)
""")

con.execute(f"""
CREATE OR REPLACE TABLE kd AS
SELECT symbol, date::DATE AS d, open, high, low, close, volume, amount, turnover_rate
FROM read_parquet({day_glob!r})
""")

# 交易日序列
con.execute("CREATE OR REPLACE TABLE cal AS SELECT DISTINCT d FROM kd ORDER BY d")
con.execute("""
CREATE OR REPLACE TABLE cal2 AS
SELECT d, lead(d) OVER (ORDER BY d) AS d1 FROM cal
""")

con.execute("""
CREATE OR REPLACE TABLE s AS
SELECT
  lu.*,
  kd.close AS c0, kd.open AS o0, kd.high AS h0, kd.volume AS v0, kd.amount AS amt0,
  n.open AS o1, n.high AS h1, n.low AS l1, n.close AS c1,
  n.volume AS v1, n.amount AS amt1, n.turnover_rate AS tr1,
  n.open / kd.close - 1.0        AS gap,
  n.close / n.open - 1.0         AS t0,          -- 开盘买、收盘卖
  n.high / n.open - 1.0          AS t0_high,     -- 开盘买的日内最大浮盈
  n.close / kd.close - 1.0       AS t1_day,      -- 昨收持有到今收
  n.low / n.open - 1.0           AS t0_dd        -- 开盘买的最大浮亏
FROM lu
JOIN kd ON kd.symbol = lu.symbol AND kd.d = lu.d
JOIN cal2 ON cal2.d = lu.d
LEFT JOIN kd n ON n.symbol = lu.symbol AND n.d = cal2.d1
""")

df = con.execute("SELECT * FROM s").df()
print("样本", df.shape, "日期", df.d.min(), df.d.max())
print("有次日数据:", df.gap.notna().sum())

# 全市场次日基准（等权）
con.execute("""
CREATE OR REPLACE TABLE mkt AS
SELECT kd.d, median(kd.close/prev.close-1) AS mkt_ret_med, avg(kd.close/prev.close-1) AS mkt_ret_avg
FROM kd JOIN kd prev ON prev.symbol=kd.symbol AND prev.d=(SELECT max(d) FROM cal c WHERE c.d<kd.d)
GROUP BY 1
""")
mkt = con.execute("SELECT * FROM mkt").df()
df = df.merge(mkt[["d", "mkt_ret_med"]], on="d", how="left")
df["excess_t0"] = df["t0"] - df["mkt_ret_med"]

df.to_parquet(f"{OUT}/samples.parquet", index=False)

df["seal_ratio"] = df.seal_amount / df.float_mcap
df["gap_bp"] = df.gap * 1e4
df["t0_bp"] = df.t0 * 1e4

# ---- 基础事实：烂板 vs 优板 ----
def bucket(row):
    if row.limit_type == "一字板":
        return "一字板"
    if row.opens == 0:
        return "硬板(0开板)"
    if row.opens <= 2:
        return "1-2次开板"
    return ">=3次开板"


df["grp"] = df.apply(bucket, axis=1)
agg = (
    df.dropna(subset=["gap"])
    .groupby("grp")
    .agg(
        n=("gap", "size"),
        gap_med=("gap", lambda s: s.median() * 100),
        gap_mean=("gap", lambda s: s.mean() * 100),
        t0_med=("t0", lambda s: s.median() * 100),
        t0_mean=("t0", lambda s: s.mean() * 100),
        t0_win=("t0", lambda s: (s > 0).mean() * 100),
        t0high_med=("t0_high", lambda s: s.median() * 100),
        day_mean=("t1_day", lambda s: s.mean() * 100),
    )
    .round(2)
)
print("\n=== 按开板次数分组（次日）===")
print(agg.to_string())

df.to_parquet(f"{OUT}/samples2.parquet", index=False)
