# -*- coding: utf-8 -*-
"""第十四步：9:35 之后买入的可交易性 + 竞价量对开盘走强的预测力"""
from __future__ import annotations

import glob
import os

import duckdb
import numpy as np
import pandas as pd

r = pd.read_parquet(".pytest_tmp/rotten/crowd.parquet")
r["d"] = pd.to_datetime(r.d)
FEE = 0.003

# 9:35 / 10:00 买入版本（T+2 收盘卖）
r["buy935_t2"] = r.c2 / r.c935 - 1
r["buyopen_t2"] = r.c2 / r.o935 - 1

r["g3"] = pd.cut(r.gap * 100, [-100, -1, 1, 100], labels=["低开<-1%", "平开±1%", "高开>1%"])
r["m3"] = pd.cut(r.r935, [-100, 0, 2, 100], labels=["5min不涨", "5min涨0-2%", "5min涨>2%"])

print("=== F. 同一形态，换买入时点（扣 0.3%）===")
rows = []
for (g, m), s in r.groupby(["g3", "m3"], observed=True):
    if len(s) < 60:
        continue
    rows.append(dict(形态=f"{g}/{m}", n=len(s),
                     开盘买=round((s.buyopen_t2 - FEE).mean() * 100, 2),
                     开盘买中位=round((s.buyopen_t2 - FEE).median() * 100, 2),
                     **{"9:35买": round((s.buy935_t2 - FEE).mean() * 100, 2),
                        "9:35买中位": round((s.buy935_t2 - FEE).median() * 100, 2),
                        "9:35买胜率": round((s.buy935_t2 > FEE).mean() * 100, 1)}))
print(pd.DataFrame(rows).to_string(index=False))

# ---- 竞价量：5min 首根量 - 1min 9:31~9:35 之和 ----
con = duckdb.connect()
con.execute("SET threads=3")
d1 = sorted(x for x in glob.glob("data/kline_minute/date=*") if os.path.isdir(x) and x.split("=")[-1] >= "2026-06-18")
d5 = [f"{x}/*.parquet" for x in d1]
d5m = [x.replace("kline_minute", "kline_5min") + "/*.parquet" for x in d1]

con.execute(f"""
CREATE OR REPLACE TABLE auc AS
SELECT s.symbol, s.d,
  max(s.amt5) AS amt5,
  max(s.vol5) AS vol5,
  sum(CASE WHEN strftime(m.datetime,'%H:%M') BETWEEN '09:31' AND '09:35' THEN m.volume END) AS vol_min,
  sum(CASE WHEN strftime(m.datetime,'%H:%M') BETWEEN '09:31' AND '09:35' THEN m.amount END) AS amt_min
FROM (
  SELECT symbol, date::DATE AS d,
    max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN amount END) AS amt5,
    max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN volume END) AS vol5
  FROM read_parquet({d5m!r}) GROUP BY 1,2
) s
LEFT JOIN (
  SELECT symbol, date::DATE AS d, datetime, volume, amount
  FROM read_parquet({d5!r})
) m ON m.symbol = s.symbol AND m.d = s.d
GROUP BY 1,2
""")
a = con.execute("SELECT * FROM auc").df()
a["d"] = pd.to_datetime(a.d)
a["auc_vol"] = (a.vol5 - a.vol_min).clip(lower=0)
a["auc_amt"] = (a.amt5 - a.amt_min).clip(lower=0)
print("\n竞价拆分覆盖 %d 行, 竞价量为负比例 %.2f%%" % (len(a), (a.auc_vol <= 0).mean() * 100))

r2 = r.merge(a[["symbol", "d", "auc_vol", "auc_amt", "vol5"]], on=["symbol", "d"], how="left")
r2["auc_ratio"] = r2.auc_vol / r2.vol5          # 竞价量 / 首5min量
r2["auc_mcap"] = r2.auc_amt / r2.float_mcap * 100
print("有竞价拆分样本", r2.auc_vol.notna().sum())

sub = r2[r2.auc_vol.notna() & (r2.auc_ratio > 0)]
print("\n=== G. 竞价强度 是否能预测「9:35 涨>2%」 ===")
sub = sub.copy()
sub["q"] = pd.qcut(sub.auc_ratio, 5, labels=["最弱", "弱", "中", "强", "最强"])
t = sub.groupby("q", observed=True).agg(
    n=("auc_ratio", "size"),
    auc_ratio=("auc_ratio", "median"),
    r935=("r935", "median"),
    hit=("r935", lambda s: (s > 2).mean() * 100),
    gap=("gap", lambda s: s.median() * 100),
    t2=("buy935_t2", lambda s: s.mean() * 100),
).round(2)
print(t.to_string())
print("\n竞价占比与 5min涨>2% 的相关 %.3f | 与 gap 相关 %.3f"
      % (sub.auc_ratio.corr(sub.r935), sub.auc_ratio.corr(sub.gap)))

r2.to_parquet(".pytest_tmp/rotten/crowd2.parquet", index=False)
