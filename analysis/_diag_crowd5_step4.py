# -*- coding: utf-8 -*-
"""精度因子构造：股权集中度、三口径换手、股东户数变化"""
from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd

con = duckdb.connect()
con.execute("SET threads=3")

# 前十大股东聚合（最新一期）
con.execute("""
CREATE OR REPLACE TABLE th AS
SELECT code, period_end, rank, ratio, is_org, hold_num
FROM read_parquet('data/shareholder/top_holders/part.parquet')
WHERE rank <= 10
""")
con.execute("""
CREATE OR REPLACE TABLE th_agg AS
SELECT code, period_end,
  sum(ratio) AS top10_ratio,
  max(CASE WHEN rank=1 THEN ratio END) AS top1_ratio,
  sum(CASE WHEN is_org='1' THEN ratio ELSE 0 END) AS org_ratio,
  count(*) AS n_holders
FROM th GROUP BY 1,2
""")
# 股东户数
con.execute("""
CREATE OR REPLACE TABLE hn AS
SELECT code, period_end, HOLDER_NUM, HOLDER_NUM_RATIO, AVG_HOLD_NUM, TOTAL_A_SHARES, CLOSE_PRICE
FROM read_parquet('data/shareholder/holder_num/part.parquet')
""")
# 股本
con.execute("""
CREATE OR REPLACE TABLE ins AS
SELECT symbol, code, total_shares, float_shares
FROM read_parquet('data/instruments/instruments.parquet')
""")

r = pd.read_parquet(".pytest_tmp/rotten/crowd5b.parquet")
r["d"] = pd.to_datetime(r.d)
r["code"] = r.symbol.str.slice(0, 6)

th = con.execute("SELECT * FROM th_agg").df()
th["period_end"] = pd.to_datetime(th.period_end)
hn = con.execute("SELECT * FROM hn").df()
hn["period_end"] = pd.to_datetime(hn.period_end)
ins = con.execute("SELECT * FROM ins").df()

# 时点对齐：取 T 日前最近一期
def latest_before(df, key="code"):
    df = df.sort_values([key, "period_end"])
    return df

# 用 merge_asof：先按 code 分组 asof
rows = []
for code, g in r.groupby("code"):
    g = g.sort_values("d")
    thc = th[th.code == code].sort_values("period_end")
    hnc = hn[hn.code == code].sort_values("period_end")
    if len(thc) == 0:
        continue
    gi = g.copy()
    gi = pd.merge_asof(gi, thc, left_on="d", right_on="period_end", direction="backward")
    if len(hnc):
        gi = pd.merge_asof(gi, hnc, left_on="d", right_on="period_end", direction="backward", suffixes=("", "_hn"))
    rows.append(gi)

r2 = pd.concat(rows, ignore_index=True)
print("时点对齐后", len(r2), "/", len(r))
print("top10_ratio 匹配", r2.top10_ratio.notna().sum(), "| holder_num 匹配", r2.HOLDER_NUM_RATIO.notna().sum())

# 股本口径
r2 = r2.merge(ins, on="symbol", how="left", suffixes=("", "_ins"))
r2["float_ratio"] = r2.float_shares / r2.total_shares
r2["total_mcap"] = r2.float_mcap * (r2.total_shares / r2.float_shares)  # 总市值(元)
r2["free_ratio"] = (1 - r2.top10_ratio / 100).clip(lower=0.05)          # 自由流通比例

# 三口径换手
r2["turn_float"] = r2.a935 / r2.float_mcap * 100        # 流通市值换手（原口径）
r2["turn_total"] = r2.a935 / r2.total_mcap * 100        # 总市值换手
r2["turn_free"] = r2.a935 / (r2.float_mcap * r2.free_ratio) * 100  # 自由流通换手

print("\n三口径换手中位:")
print(r2[["turn_total", "turn_float", "turn_free"]].median().round(3).to_dict())
print("\n关键因子分布:")
print(r2[["top10_ratio", "top1_ratio", "org_ratio", "float_ratio", "free_ratio", "HOLDER_NUM_RATIO"]]
      .describe(percentiles=[0.1, 0.25, 0.5, 0.75, 0.9]).round(2).to_string())

r2.to_parquet(".pytest_tmp/rotten/crowd5c.parquet", index=False)
print("\n保存", len(r2))
