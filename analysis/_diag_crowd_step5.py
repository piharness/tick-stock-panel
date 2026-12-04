# -*- coding: utf-8 -*-
"""第十五步：拥挤的形状画像 + 开盘首分钟集中度"""
from __future__ import annotations

import glob
import os

import duckdb
import numpy as np
import pandas as pd

r = pd.read_parquet(".pytest_tmp/rotten/crowd.parquet")
r["d"] = pd.to_datetime(r.d)
FEE = 0.003
r["buy935_t2"] = r.c2 / r.c935 - 1
r["buyopen_t2"] = r.c2 / r.o935 - 1

# ---- 1. 纯换手口径的拥挤度 ----
r["cq"] = pd.qcut(r.turn_open, 5, labels=["Q1最冷", "Q2", "Q3", "Q4", "Q5最挤"])
t = r.groupby("cq", observed=True).agg(
    n=("turn_open", "size"),
    首5min换手=("turn_open", "median"),
    gap=("gap", lambda s: s.median() * 100),
    r935=("r935", "median"),
    开盘买T2=("buyopen_t2", lambda s: (s.mean() - FEE) * 100),
    追935买T2=("buy935_t2", lambda s: (s.mean() - FEE) * 100),
    追935中位=("buy935_t2", lambda s: (s.median() - FEE) * 100),
    追935胜率=("buy935_t2", lambda s: (s > FEE).mean() * 100),
).round(2)
print("=== H. 按次日首5min换手（拥挤度）五分位 ===")
print(t.to_string())

# ---- 2. 最挤 20% 的画像 ----
r["hot"] = r.turn_open >= r.turn_open.quantile(0.8)
print("\n=== I. 最挤 20%% 的画像 vs 全体 ===")
rows = []
for col, lab in [("mcap_yi", "流通市值(亿)"), ("boards", "连板数"), ("opens", "开板次数"),
                 ("turn_prev", "涨停日换手%"), ("seal_pct", "封单/流通%"), ("first_h", "首封时刻")]:
    rows.append(dict(特征=lab, 最挤20=round(r[r.hot][col].median(), 2), 全体=round(r[col].median(), 2),
                     P25=round(r[r.hot][col].quantile(0.25), 2), P75=round(r[r.hot][col].quantile(0.75), 2)))
print(pd.DataFrame(rows).to_string(index=False))
print("\n最挤20%% 中 首板占比 %.1f%% | 3板及以上占比 %.1f%% | 9-10点封板占比 %.1f%% | 封单>1%% 占比 %.1f%%"
      % ((r[r.hot].boards == 1).mean() * 100, (r[r.hot].boards >= 3).mean() * 100,
         ((r[r.hot].first_h >= 9) & (r[r.hot].first_h < 10)).mean() * 100,
         (r[r.hot].seal_pct > 1).mean() * 100))

# ---- 3. 交点：最挤 ∩ 开盘已拉升 ----
print("\n=== J. 拥挤度 × 首5min涨幅 的九宫格（9:35 买入 -> T+2 收盘，扣0.3%）===")
r["m3"] = pd.cut(r.r935, [-100, 0, 2, 100], labels=["不涨", "涨0-2%", "涨>2%"])
r["c3"] = pd.cut(r.turn_open, [0, 1.5, 3, 100], labels=["低换手<1.5%", "中1.5-3%", "高>3%"])
piv = r.pivot_table(index="c3", columns="m3", values="buy935_t2", aggfunc=lambda s: (s.mean() - FEE) * 100, observed=True).round(2)
pivn = r.pivot_table(index="c3", columns="m3", values="buy935_t2", aggfunc="size", observed=True)
print("收益%:"); print(piv.to_string())
print("样本:"); print(pivn.to_string())

# ---- 4. 开盘首分钟集中度（1min 数据，2026-06 起）----
con = duckdb.connect(); con.execute("SET threads=3")
d1 = sorted(x for x in glob.glob("data/kline_minute/date=*") if os.path.isdir(x))
f1 = [f"{x}/*.parquet" for x in d1]
con.execute(f"""
CREATE OR REPLACE TABLE m1 AS
SELECT symbol, date::DATE AS d,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:31' THEN volume END) AS v931,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:31' THEN amount END) AS a931,
  sum(CASE WHEN strftime(datetime,'%H:%M') BETWEEN '09:31' AND '09:35' THEN volume END) AS v935
FROM read_parquet({f1!r}) GROUP BY 1,2
""")
m1 = con.execute("SELECT * FROM m1").df(); m1["d"] = pd.to_datetime(m1.d)
r3 = r.merge(m1, on=["symbol", "d"], how="left")
r3["fmin"] = r3.v931 / r3.v935
r3["fmin_mcap"] = r3.a931 / r3.float_mcap * 100
ok = r3[r3.fmin.notna() & (r3.fmin > 0)].copy()
print("\n=== K. 开盘首分钟占首5min成交量的比例（n=%d）===" % len(ok))
ok["q"] = pd.qcut(ok.fmin, 5, labels=["最分散", "较散", "中", "较集中", "最集中"])
t2 = ok.groupby("q", observed=True).agg(
    n=("fmin", "size"), 首分钟占比=("fmin", lambda s: s.median() * 100),
    r935=("r935", "median"), gap=("gap", lambda s: s.median() * 100),
    追935=("buy935_t2", lambda s: (s.mean() - FEE) * 100),
    胜率=("buy935_t2", lambda s: (s > FEE).mean() * 100),
).round(2)
print(t2.to_string())
print("首分钟占比 与 r935 相关 %.3f | 与 turn_open 相关 %.3f"
      % (ok.fmin.corr(ok.r935), ok.fmin.corr(ok.turn_open)))

r3.to_parquet(".pytest_tmp/rotten/crowd3.parquet", index=False)
ok.to_parquet(".pytest_tmp/rotten/crowd3_1min.parquet", index=False)
