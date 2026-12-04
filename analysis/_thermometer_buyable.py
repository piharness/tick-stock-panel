# -*- coding: utf-8 -*-
"""
决定性实验: 可成交性(买不进)摩擦
================================
前述回测"永远打板日均+1.11%"违反市场共识, 因为理想化地假设了
"T日涨停价能买到所有换手板"。

真实打板的核心摩擦: 好板(一字/秒板/封单大)买不进, 能买进的是烂板(反复开板)。
用 opens(开板次数) 作"可买进性"代理:
  opens 越大 = 越容易买进 = 越可能是烂板

检验: 若"能买进的部分(opens高)"次日溢价显著低于"买不进的部分(opens低)",
      则散户实际吃到的是负期望 -> 负和游戏成立, 且与温度计无关(结构性)。
"""
import os
import glob
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")

pool = {}
for f in sorted(glob.glob(os.path.join(DATA, "limit_up_pool", "date=*.parquet"))):
    d = os.path.basename(f).replace("date=", "").replace(".parquet", "")
    pool[d] = pd.read_parquet(f)
dates = sorted(pool.keys())

kfiles = sorted(glob.glob(os.path.join(DATA, "kline_daily_enriched", "date=*", "part.parquet")))
kmap = {f.split("date=")[1].split(os.sep)[0]: f for f in kfiles}
def cpx(d):
    if d not in kmap: return {}
    k = pd.read_parquet(kmap[d])
    return dict(zip(k["symbol"], k["change_pct"]))

# 收集: 每只涨停票的 (opens, limit_type, first_seal时间, 次日溢价)
recs = []
for i, d in enumerate(dates):
    if i + 1 >= len(dates): break
    nxt = cpx(dates[i + 1])
    if not nxt: continue
    df = pool[d]
    for _, r in df.iterrows():
        p = nxt.get(r["symbol"])
        if p is None or np.isnan(p): continue
        recs.append(dict(
            opens=int(r["opens"]), limit_type=r["limit_type"],
            first_seal=r["first_seal"], boards=int(r["boards"]),
            premium_next=float(p), change_pct=float(r["change_pct"]),
        ))
r = pd.DataFrame(recs)
print(f"总涨停样本 {len(r)} 只 (剔掉无次日数据)\n")

# 1) opens 分组: 0(一次封死, 买不进) vs 1-2 vs >=3(反复开板, 买得进)
r["buyable"] = pd.cut(r["opens"], [-1, 0, 2, 100], labels=["0次开板(买不进)", "1-2次", ">=3次(买得进)"])
g = r.groupby("buyable", observed=True).agg(
    n=("premium_next", "size"), prem=("premium_next", "mean"),
    prem_med=("premium_next", "median"), win=("premium_next", lambda s: (s > 0).mean()),
)
print("=== 次日溢价 vs 可买进性(opens) ===")
print((g.assign(prem=(g["prem"]*100).round(2), prem_med=(g["prem_med"]*100).round(2), win=(g["win"]*100).round(1))).to_string())
print()

# 2) 一字板 vs 换手板 (一字板买不进, 换手板可能买进)
g2 = r.groupby("limit_type").agg(
    n=("premium_next", "size"), prem=("premium_next", "mean"), win=("premium_next", lambda s: (s > 0).mean()))
print("=== 次日溢价 vs 板型 ===")
print((g2.assign(prem=(g2["prem"]*100).round(2), win=(g2["win"]*100).round(1))).to_string())
print()

# 3) 换手板中, 进一步按 opens 分(换手板里 opens=0 也是秒板买不进)
hn = r[r["limit_type"] == "换手板"]
hn["buyable"] = pd.cut(hn["opens"], [-1, 0, 2, 100], labels=["换手板0开板", "换手板1-2次", "换手板>=3次"])
g3 = hn.groupby("buyable", observed=True).agg(
    n=("premium_next", "size"), prem=("premium_next", "mean"), win=("premium_next", lambda s: (s > 0).mean()))
print("=== 换手板内: 可买进性 vs 次日溢价 ===")
print((g3.assign(prem=(g3["prem"]*100).round(2), win=(g3["win"]*100).round(1))).to_string())
print()

# 4) 核心结论量: 散户实际能买进的(换手板且opens>=3) 的净期望 (扣0.2%成本)
buyable_real = hn[hn["opens"] >= 3]["premium_next"] - 0.002
print(f"=== 散户实际可买进部分(换手板&开板>=3次) ===")
print(f"  n={len(buyable_real)}  日均净 {buyable_real.mean()*100:+.2f}%  胜率 {(buyable_real>0).mean()*100:.1f}%")

# 对照: 散户买不进的(一字板 + 换手板0开板)
no_buy = r[(r["limit_type"] == "一字板") | ((r["limit_type"] == "换手板") & (r["opens"] == 0))]
print(f"=== 散户买不进的部分(一字板+换手板0开板) ===")
print(f"  n={len(no_buy)}  日均溢价 {no_buy['premium_next'].mean()*100:+.2f}%  胜率 {(no_buy['premium_next']>0).mean()*100:.1f}%")
