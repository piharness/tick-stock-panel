# -*- coding: utf-8 -*-
"""证伪：「可通过调整『冷静票+最优精度』的条件来显著提高 alpha 和胜率」。

冷静票 = 首板 & 涨停日换手<15% & 自由流通换手<8%。
最优精度 = 往「热」方向收紧（涨幅>5%、换手3-8%、首封<10点），上一轮已证能抬高再次涨停率。
本轮检验：这套条件能否同时抬高 alpha(5日超额) 和 胜率。
关键：用两种口径——原口径 ex5(开盘买) 与 修正 ex5_935(9:35买)，后者才是可实现 alpha。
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

# ---- 再次涨停 flag（用于对照：再次涨停率 vs alpha 的背离）----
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

# 可实现 alpha：9:35 按 c935 买入（信号 9:35 才确认，开盘价买不到）
r["ret5_935"] = (1 + r.ret5) * (r.o935 / r.c935) - 1.0
r["ex5_935"] = r.ret5_935 - r.mkt5

fh = r.first_seal.str.slice(0, 2).astype(int)  # 首封小时

def report(mask, label):
    s = r[mask & r.ex5.notna()].copy()
    if len(s) == 0:
        print(f"  {label:<42} n=0")
        return
    e, e935 = s.ex5, s.ex5_935
    print(f"  {label:<42} n={len(s):>4} | "
          f"ex5(开盘) 均值{e.mean()*100:>6.2f}% 中位{e.median()*100:>6.2f}% 胜率{(e>0).mean()*100:>5.1f}% | "
          f"ex5_935(9:35) 均值{e935.mean()*100:>6.2f}% 中位{e935.median()*100:>6.2f}% 胜率{(e935>0).mean()*100:>5.1f}%")

calm = (r.boards == 1) & (r.turn_prev < 15) & (r.r_935 > 0.02) & (r.turn_free < 8)
optD = calm & (r.r_935 > 0.05) & (r.turn_free >= 3)          # 最优精度D
optF = optD & (fh < 10)                                       # 最优精度F(+首封<10点)

print("=== 1. 冷静基线 vs 最优精度 的 alpha/胜率（两种口径）===")
report(calm, "冷静基线(涨幅>2%, 换手<8%)")
report(optD, "最优精度D(涨幅>5%, 换手3-8%)")
report(optF, "最优精度F(再加首封<10点)")
report(r.boards.notna(), "全烂板(对照)")

print("\n=== 2. 显著性：最优精度D vs 冷静基线 ===")
a, b = r[optD], r[calm]
for col, nm in [("ex5", "ex5(开盘)"), ("ex5_935", "ex5_935(9:35)")]:
    x1, x2 = a[col].dropna(), b[col].dropna()
    t = (x1.mean() - x2.mean()) / np.sqrt(x1.var(ddof=1) / len(x1) + x2.var(ddof=1) / len(x2))
    w1, w2 = (x1 > 0).mean(), (x2 > 0).mean()
    pp = (x1 > 0).sum() + (x2 > 0).sum()
    pw = pp / (len(x1) + len(x2))
    zw = (w1 - w2) / np.sqrt(pw * (1 - pw) * (1 / len(x1) + 1 / len(x2)))
    print(f"  {nm}: 均值差 {x1.mean()*100-x2.mean()*100:+.2f}pp t={t:+.2f} p={z2p(t):.3f} | "
          f"胜率差 {w1*100-w2*100:+.1f}pp z={zw:+.2f} p={z2p(zw):.3f}")

print("\n=== 3. 冷静票内：往「热」方向逐格调整，alpha/胜率怎么变 ===")
r["_r5"] = pd.cut(r.r_935, [0.02, 0.03, 0.05, 0.08, 2], labels=["2-3%", "3-5%", "5-8%", ">8%"])
r["_tf"] = pd.cut(r.turn_free, [0, 2, 3, 5, 8], labels=["<2%", "2-3%", "3-5%", "5-8%"])
for dim, lab in [("_r5", "首5min涨幅"), ("_tf", "自由流通换手")]:
    t = r[calm].groupby(dim, observed=True).agg(
        n=("ex5", "size"),
        再板率=("rl", lambda s: s.mean() * 100),
        ex5=("ex5", lambda s: s.mean() * 100),
        ex5_935=("ex5_935", lambda s: s.mean() * 100),
        胜率935=("ex5_935", lambda s: (s > 0).mean() * 100)).round(2)
    print(f"\n-- 冷静票内按 {lab} --")
    print(t.to_string())

print("\n=== 4. 再次涨停率 与 alpha 的背离 ===")
x = r[calm].rl.astype(float)
y = r[calm].ex5_935
print(f"  冷静票内 再次涨停 vs ex5_935 相关 = {x.corr(y):+.3f}")
