# -*- coding: utf-8 -*-
"""证伪：「无法通过提高精度，提高冷静票的涨停概率」。

冷静票 = 首板 & 涨停日换手<15% & 自由流通换手<8%（策略的"不拥挤"画像）。
在冷静票内部穷举各因子的精度分档，看能否把「再次涨停概率」显著抬升；
并与"拥挤票"(自由流通换手>=8%) 对照，检验是否存在天花板。
"""
from __future__ import annotations

import glob
import math
import os

import duckdb
import numpy as np
import pandas as pd

def z2p(z):
    return math.erfc(abs(z) / math.sqrt(2.0))

con = duckdb.connect()
con.execute("SET threads=3")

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

def relimit(sym, t, a=1, b=6):
    i0 = di.get(t)
    if i0 is None:
        return np.nan
    for k in range(a, b + 1):
        if i0 + k >= len(cal):
            return np.nan
        if (sym, cal.d.iloc[i0 + k].strftime("%Y-%m-%d")) in lu_set:
            return True
    return False

r["rl"] = [relimit(s, t) for s, t in zip(r.symbol, r.d.astype(str))]
r = r[r.rl.notna()].copy()

# ---- 冷静 / 拥挤 定义 ----
calm = (r.r_935 > 0.02) & (r.boards == 1) & (r.turn_prev < 15) & (r.turn_free < 8)
crowd = (r.boards == 1) & (r.turn_prev < 15) & (r.turn_free >= 8)  # 对照：同样首板低换手但拥挤
r["class"] = np.where(calm, "冷静", np.where(crowd, "拥挤(>=8%)", "其他"))

def summ(s, label):
    s = s[s.rl.notna()]
    if len(s) == 0:
        print(f"  {label:<40} n=0")
        return
    print(f"  {label:<40} n={len(s):>4} 再次涨停概率 {s.rl.mean()*100:>5.2f}%")

print("=== 1. 冷静 vs 拥挤 的再次涨停概率（同为首板+涨停日换手<15%）===")
summ(r[r["class"] == "冷静"], "冷静票(自由流通换手<8%)")
summ(r[r["class"] == "拥挤(>=8%)"], "拥挤票(自由流通换手>=8%)")

print("\n=== 2. 冷静票内部：各因子精度分档的再次涨停概率 ===")
calm_r = r[calm].copy()

def buckets(s, col, bins, labels):
    s = s[s[col].notna()].copy()
    s["_b"] = pd.cut(s[col], bins, labels=labels)
    t = s.groupby("_b", observed=True).agg(n=("rl", "size"), p=("rl", lambda x: x.mean() * 100)).round(2)
    print(f"\n-- {col} --")
    print(t.to_string())

buckets(calm_r, "turn_free", [0, 2, 3, 5, 8], ["<2%", "2-3%", "3-5%", "5-8%"])
buckets(calm_r, "r_935", [0.02, 0.03, 0.05, 0.08, 2.0], ["2-3%", "3-5%", "5-8%", ">8%"])
buckets(calm_r, "turn_prev", [0, 6, 9, 12, 15], ["<6%", "6-9%", "9-12%", "12-15%"])
buckets(calm_r, "seal_pct", [0, 0.2, 0.5, 1, 2, 100], ["<0.2%", "0.2-0.5%", "0.5-1%", "1-2%", ">2%"])
buckets(calm_r, "mcap_yi", [0, 40, 80, 150, 10000], ["<40亿", "40-80亿", "80-150亿", ">150亿"])
buckets(calm_r, "org_ratio", [0, 15, 30, 50, 100], ["<15%", "15-30%", "30-50%", ">50%"])
buckets(calm_r, "top10_ratio", [0, 40, 50, 62, 65, 75, 100], ["<40%", "40-50%", "50-62%", "62-65%", "65-75%", ">75%"])

# 首封时间
calm_r["fh"] = calm_r.first_seal.str.slice(0, 2).astype(int)
buckets(calm_r, "fh", [0, 10, 11, 13, 14, 16], ["<10点", "10-11点", "11-13点", "13-14点", ">14点"])

print("\n=== 3. 精度组合：冷静票内最优组合 vs 基线 ===")
combos = [
    ("冷静基线(自由换手<8%)", calm),
    ("+ 自由换手 3-8%", calm & (r.turn_free >= 3)),
    ("+ 自由换手 3-8% & 首5min>5%", calm & (r.turn_free >= 3) & (r.r_935 > 0.05)),
    ("+ 自由换手 3-8% & 涨停日换手 9-15%", calm & (r.turn_free >= 3) & (r.turn_prev >= 9)),
    ("+ 三者:3-8% & r935>5% & 换手9-15%", calm & (r.turn_free >= 3) & (r.r_935 > 0.05) & (r.turn_prev >= 9)),
    ("+ 三者 & 封单<0.5%", calm & (r.turn_free >= 3) & (r.r_935 > 0.05) & (r.turn_prev >= 9) & (r.seal_pct < 0.5)),
    ("拥挤对照(自由换手>=8%)", crowd),
]
rows = []
for name, m in combos:
    s = r[m]
    if len(s) == 0:
        rows.append((name, 0, np.nan))
        continue
    rows.append((name, len(s), s.rl.mean() * 100))
    print(f"  {name:<42} n={len(s):>4} 再次涨停概率 {s.rl.mean()*100:>5.2f}%")

print("\n=== 4. 显著性：冷静内最优组合 vs 冷静基线 ===")
a = r[calm & (r.turn_free >= 3) & (r.r_935 > 0.05) & (r.turn_prev >= 9)]
b = r[calm]
k1, n1 = a.rl.sum(), len(a)
k2, n2 = b.rl.sum(), len(b)
p1, p2 = k1 / n1, k2 / n2
pp = (k1 + k2) / (n1 + n2)
z = (p1 - p2) / np.sqrt(pp * (1 - pp) * (1 / n1 + 1 / n2))
print(f"  最优组合 {p1*100:.2f}% vs 冷静基线 {p2*100:.2f}%  z={z:+.2f}  单边p={0.5*z2p(z):.4f}")

# 天花板：冷静票能否摸到拥挤票的水平
print("\n=== 5. 天花板检验：冷静票最优组合 vs 拥挤票 ===")
c = r[crowd]
k3, n3 = c.rl.sum(), len(c)
p3 = k3 / n3
z2 = (p1 - p3) / np.sqrt(p1 * (1 - p1) / n1 + p3 * (1 - p3) / n3)
print(f"  冷静最优 {p1*100:.2f}% (n={n1}) vs 拥挤 {p3*100:.2f}% (n={n3})  z={z2:+.2f}  p={z2p(z2):.4f}")
