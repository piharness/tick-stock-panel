# -*- coding: utf-8 -*-
"""第五步（口径修正版）：全 5 分钟原始价，rebuild 微观结构 + 信号回测

修正点：5min 数据是不复权原始价，日K close 是前复权。此前 c1500/o1 混算，
历史样本失真。此处统一用 5min：o935(开盘价) / c935 / c1000 / c1500 / prev c1500。
"""
from __future__ import annotations

import glob
import os

import duckdb
import pandas as pd

con = duckdb.connect()
con.execute("SET threads=3")
os.makedirs(".pytest_tmp/rotten", exist_ok=True)

dirs = sorted(d for d in glob.glob("data/kline_5min/date=*") if os.path.isdir(d) and d.split("=")[-1] >= "2025-11-01")
files = [f"{d}/*.parquet" for d in dirs]

con.execute(f"""
CREATE OR REPLACE TABLE m5 AS
SELECT symbol, date::DATE AS d,
  count(*) AS nbar,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN open  END) AS o935,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN close END) AS c935,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN amount END) AS a935,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN high END) AS h935,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN low  END) AS l935,
  max(CASE WHEN strftime(datetime,'%H:%M')='10:00' THEN close END) AS c1000,
  max(CASE WHEN strftime(datetime,'%H:%M')='15:00' THEN close END) AS c1500,
  sum(amount) AS amt_day
FROM read_parquet({files!r})
GROUP BY 1,2
""")
print("m5 rows", con.execute("select count(*) from m5").fetchone())

con.execute("CREATE OR REPLACE TABLE cal AS SELECT DISTINCT d FROM m5 ORDER BY d")
con.execute("CREATE OR REPLACE TABLE cal2 AS SELECT d, lag(d) OVER (ORDER BY d) AS dprev, lead(d) OVER (ORDER BY d) AS dnext FROM cal")

con.execute("""
CREATE OR REPLACE TABLE px AS
SELECT a.symbol, a.d, c.dnext,
  a.o935, a.c935, a.a935, a.h935, a.l935, a.c1000, a.c1500, a.amt_day, a.nbar,
  b.c1500 AS prev_close,
  a.o935 / b.c1500 - 1.0   AS gap,
  a.c1500 / a.o935 - 1.0   AS t0,
  a.c1500 / a.c935 - 1.0   AS t935,
  a.c1000 / a.c935 - 1.0   AS t935_1000,
  a.h935 / a.o935 - 1.0    AS r_935,
  a.a935 / a.amt_day       AS amt_share
FROM m5 a
JOIN cal2 c ON c.d = a.d
LEFT JOIN m5 b ON b.symbol = a.symbol AND b.d = c.dprev
""")

# 涨停池接上
con.execute("""
CREATE OR REPLACE TABLE lu AS
SELECT strptime(regexp_extract(filename,'date=([0-9-]+)',1),'%Y-%m-%d')::DATE AS d,
  symbol, name, first_seal, last_seal, opens, high_days, boards, limit_type,
  seal_amount, turnover_rate, float_mcap
FROM read_parquet('data/limit_up_pool/date=*.parquet', filename=true)
""")

con.execute("""
CREATE OR REPLACE TABLE s AS
SELECT lu.*, lu.d AS t_day, p.d AS d, p.gap, p.t0, p.t935, p.t935_1000, p.r_935,
  p.amt_share, p.a935, p.o935, p.c935, p.c1500, p.prev_close, p.nbar,
  lu.seal_amount / lu.float_mcap AS seal_ratio
FROM lu JOIN cal2 c ON c.d = lu.d JOIN px p ON p.symbol = lu.symbol AND p.d = c.dnext
""")
df = con.execute("SELECT * FROM s").df()
print("样本", df.shape, df.d.min(), df.d.max())
print("nbar 分布", df.nbar.value_counts().head().to_dict())

df["is_rotten"] = (df.opens >= 3) | ((df.opens >= 2) & (df.seal_ratio < 0.005)) | (df.first_seal >= "14:30")
df["is_hard"] = (df.opens == 0) & (df.limit_type != "一字板")
df["ym"] = pd.to_datetime(df.d).dt.to_period("M").astype(str)
df.to_parquet(".pytest_tmp/rotten/micro5.parquet", index=False)

r = df[df.is_rotten]
print("\n烂板 %d 硬板 %d" % (len(r), df.is_hard.sum()))
print("\n=== 烂板次日 gap（5min 口径，%）===")
print((r.gap.describe(percentiles=[0.1, 0.25, 0.5, 0.75, 0.9]) * 100).round(2).to_string())
print("低开占比 %.1f%% | gap<=-1%% %.1f%% | gap<=-2%% %.1f%%"
      % ((r.gap < 0).mean() * 100, (r.gap <= -0.01).mean() * 100, (r.gap <= -0.02).mean() * 100))
print("\n=== 硬板 gap（%）===")
print((df[df.is_hard].gap.describe(percentiles=[0.1, 0.25, 0.5, 0.75, 0.9]) * 100).round(2).to_string())
print("\n=== 烂板次日 T0(开盘->收盘) 与首 5min ===")
print(r[["t0", "t935", "r_935", "amt_share"]].describe(percentiles=[0.25, 0.5, 0.75]).mul(100).round(2).to_string())
print("首5min成交额(亿) 分位:", (r.a935 / 1e8).describe(percentiles=[0.25, 0.5, 0.75]).round(2).to_dict())
