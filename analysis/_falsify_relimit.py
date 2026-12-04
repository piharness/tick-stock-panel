# -*- coding: utf-8 -*-
"""证伪：「这个策略下再次涨停概率没有显著增加，涨停是其他因素」。

对 rotten-board-crowding-precision.md 的增强策略，检验其是否显著提升「再次涨停」概率，
以及三个精度因子（前十大占比/机构占比/自由流通换手）是否对再次涨停有独立贡献。
"""
from __future__ import annotations

import glob
import os

import duckdb
import math

import numpy as np
import pandas as pd

def z2p(z):
    """双侧 p 值（标准正态）"""
    return math.erfc(abs(z) / math.sqrt(2.0))

con = duckdb.connect()
con.execute("SET threads=3")

# ---- 交易日历（日K）----
day_dirs = sorted(d for d in glob.glob("data/kline_daily_enriched/date=*")
                  if os.path.isdir(d) and d.split("=")[-1] >= "2025-11-01")
cal = sorted(d.split("=")[-1] for d in day_dirs)
cal = pd.to_datetime(cal)
cal = pd.DataFrame({"d": cal}).sort_values("d").reset_index(drop=True)
cal["i"] = np.arange(len(cal))

# ---- 涨停池：全部 (symbol, date) 涨停事件 ----
con.execute("""
CREATE OR REPLACE TABLE lu AS
SELECT strptime(regexp_extract(filename,'date=([0-9-]+)',1),'%Y-%m-%d')::DATE AS d,
       symbol, boards
FROM read_parquet('data/limit_up_pool/date=*.parquet', filename=true)
""")
lu = con.execute("SELECT DISTINCT symbol, d FROM lu").df()
lu["d"] = pd.to_datetime(lu.d)
lu_set = set(zip(lu.symbol, lu.d.astype(str)))
print("涨停池事件数", len(lu))

# ---- 烂板样本 ----
r = pd.read_parquet(".pytest_tmp/rotten/crowd5d.parquet")
r["d"] = pd.to_datetime(r.d)
base = (r.r_935 > 0.02) & (r.boards == 1) & (r.turn_prev < 15)
enh = base & (r.turn_free < 8) & (r.top10_ratio >= 40) & (r.top10_ratio <= 65) & (r.org_ratio < 30)
r["grp"] = np.where(enh, "增强", np.where(base, "基线", "其余烂板"))

# 交易日历：为每个 T 找 T+1..T+6
di = dict(zip(cal.d.astype(str), cal.i))
r["_i"] = r.d.astype(str).map(di)

def relimit_within(t, n_start=1, n_end=6):
    """T 之后第 n_start~n_end 个交易日内是否再次涨停"""
    if pd.isna(t):
        return np.nan
    i0 = di.get(t)
    if i0 is None:
        return np.nan
    hit = False
    for k in range(n_start, n_end + 1):
        if i0 + k >= len(cal):
            break
        dd = cal.d.iloc[i0 + k].strftime("%Y-%m-%d")
        # 需要 symbol —— 在函数外用闭包
    return hit

# 上面函数拿不到 symbol，改为向量化 + 逐行
res = []
for sym, t, grp in zip(r.symbol, r.d.astype(str), r.grp):
    i0 = di.get(t)
    if i0 is None:
        res.append(np.nan)
        continue
    hit = False
    for k in range(1, 7):  # T+1 .. T+6
        if i0 + k >= len(cal):
            break
        dd = cal.d.iloc[i0 + k].strftime("%Y-%m-%d")
        if (sym, dd) in lu_set:
            hit = True
            break
    res.append(hit)
r["relimit"] = np.array(res)

# 只保留能判定（T 在日历内且 T+6 不越界）的样本
r = r[r.relimit.notna()].copy()
print("\n样本（T 到 T+6 都在日历内）:", len(r))

def rate(s):
    return s.relimit.mean() * 100, s.relimit.sum(), len(s)

print("\n=== 再次涨停概率（T+1..T+6，6 个交易日窗口）===")
groups = [("全部烂板", r), ("其余烂板", r[r.grp == "其余烂板"]),
          ("基线(拉升>2%+首板+换手<15%)", r[r.grp == "基线"]),
          ("增强(全叠加)", r[r.grp == "增强"])]
for name, s in groups:
    p, k, n = rate(s)
    print(f"  {name:<32} n={n:>4}  再次涨停 {k:>3} 笔  概率 {p:>5.2f}%")

# 显著性：增强 vs 其余烂板、增强 vs 全部
a = r[r.grp == "增强"]
b_all = r[r.grp != "增强"]
b_base = r[r.grp == "基线"]
for nm, b in [("增强 vs 其余(含基线)", b_all), ("增强 vs 基线", b_base)]:
    k1, n1 = a.relimit.sum(), len(a)
    k2, n2 = b.relimit.sum(), len(b)
    p1, p2 = k1 / n1, k2 / n2
    pp = (k1 + k2) / (n1 + n2)
    se = np.sqrt(pp * (1 - pp) * (1 / n1 + 1 / n2))
    z = (p1 - p2) / se
    pv = z2p(z)
    print(f"  {nm}: {p1*100:.2f}% vs {p2*100:.2f}%  z={z:+.2f}  p={pv:.4f}  {'显著' if pv<0.05 else '不显著'}")

# 卡方（2x2 用 z 近似）
for nm, b in [("增强 vs 其余", b_all), ("增强 vs 基线", b_base)]:
    k1, n1 = a.relimit.sum(), len(a)
    k2, n2 = b.relimit.sum(), len(b)
    p1, p2 = k1 / n1, k2 / n2
    pp = (k1 + k2) / (n1 + n2)
    z = (p1 - p2) / np.sqrt(pp * (1 - pp) * (1 / n1 + 1 / n2))
    print(f"  卡方({nm}): chi2={z**2:.2f} p={z2p(z):.4f}")

# ---- 三个精度因子对再次涨停的区分度 ----
print("\n=== 三个精度因子对『再次涨停』的区分度（全部烂板内）===")
def q2(s, col, bins, labels):
    s = s[s[col].notna()].copy()
    s["_b"] = pd.cut(s[col], bins, labels=labels)
    t = s.groupby("_b", observed=True).agg(
        n=("relimit", "size"), k=("relimit", "sum"),
        p=("relimit", lambda x: x.mean() * 100)).round(2)
    print(f"\n-- {col} --")
    print(t.to_string())

q2(r, "top10_ratio", [0, 32, 40, 65, 75, 100], ["<32(分散)", "32-40", "40-65(策略)", "65-75", ">75(过度集中)"])
q2(r, "org_ratio", [0, 15, 30, 50, 100], ["<15%", "15-30%", "30-50%", ">50%"])
q2(r, "turn_free", [0, 3, 8, 15, 100], ["<3%", "3-8%", "8-15%", ">15%"])

# 因子与再次涨停的相关/单调性
print("\n因子与再次涨停(relimit) 的点双列相关:")
for c in ["top10_ratio", "org_ratio", "turn_free", "r_935", "turn_prev", "boards", "seal_pct", "mcap_yi"]:
    s = r[[c, "relimit"]].dropna()
    if len(s) > 50 and s[c].nunique() > 2:
        print(f"  {c:<14} corr = {s[c].corr(s.relimit):+.3f}")
