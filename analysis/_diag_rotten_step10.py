# -*- coding: utf-8 -*-
"""第十步：最终稳健版 —— 横截面超预期定义、T+1 组合、容量、稳定性"""
from __future__ import annotations

import numpy as np
import pandas as pd

r = pd.read_parquet(".pytest_tmp/rotten/t1.parquet")
r["d"] = pd.to_datetime(r.d)
r["q"] = r.d.dt.to_period("Q").astype(str)
r["ym"] = r.d.dt.to_period("M").astype(str)

# 横截面 z（同日烂板 gap 标准化）
r["z"] = r.groupby("d").gap.transform(lambda s: (s - s.mean()) / s.std() if s.std() > 0 else np.nan)
# 市场中性：减同日全市场 t0 中位（用 gap 的横截面均值近似不做，改用已有 ex_t0 思路）
FEE = 0.0030
print("样本", len(r), "| T+2 可用", r.r_hold_close.notna().sum())

def S(s, name, fee=FEE):
    s = (s - fee).dropna()
    if len(s) < 30: return None
    return dict(sig=name, n=len(s), 均值=round(s.mean()*100,2), 中位=round(s.median()*100,2),
                胜率=round((s>0).mean()*100,1), 夏普=round(s.mean()/s.std()*np.sqrt(250),2) if s.std() else np.nan)

print("\n=== N. 横截面超预期（z）在 T+1 制度下 ===")
rows=[]
for lab,m in [("z<-1", r.z<-1), ("z<-0.5", r.z<-0.5), ("|z|<0.5", r.z.abs()<0.5), ("z>1", r.z>1)]:
    rows.append(S(r[m].r_hold_close, f"{lab} T+2收盘卖"))
    rows.append(S(r[m].r_hold_open, f"{lab} T+2开盘卖"))
print(pd.DataFrame([x for x in rows if x]).to_string(index=False))

print("\n=== O. 组合：T+1 开盘买 -> T+2 收盘卖（日等权）===")
def port(mask, name, min_n=1, cap=99):
    s = r[mask & r.r_hold_close.notna()].copy()
    cnt = s.groupby("d").size()
    keep = cnt[cnt >= min_n].index
    s = s[s.d.isin(keep)]
    # 每日最多 cap 只（按首5min成交额，模拟只能用流动性最好的）
    if cap < 99:
        s = s.sort_values("a935", ascending=False).groupby("d").head(cap)
    g = s.groupby("d").r_hold_close.mean() - FEE
    alld = pd.Series(sorted(r.d.unique()))
    g = g.reindex(alld).fillna(0.0)
    eq = (1+g).cumprod(); yrs=len(g)/250
    print(f"  {name:<30} 天数{len(s.groupby('d')):>3} 日笔数{s.groupby('d').size().mean():>5.1f} "
          f"日均{g.mean()*100:>6.2f}% 中位{g.median()*100:>6.2f}% 年化{(eq.iloc[-1]**(1/yrs)-1)*100:>7.1f}% "
          f"夏普{g.mean()/g.std()*np.sqrt(250):>5.2f} 回撤{(eq/eq.cummax()-1).min()*100:>6.1f}%")
    return g

g1 = port(r.gap<=-0.01, "低开<=-1% 全买")
g2 = port(r.gap<=-0.01, "低开<=-1% 仅n>=3的日子", min_n=3)
g3 = port(r.gap<=-0.01, "低开<=-1% 每日最多3只(流动性)", cap=3)
g4 = port(r.z<-1, "超预期 z<-1 全买")
g5 = port(r.z<-1, "超预期 z<-1 每日最多3只", cap=3)
g6 = port(r.is_hard&(r.gap<=-0.01), "对照 硬板低开<=-1%")

print("\n=== P. 分半年（T+1，低开<=-1%）===")
for lab, m in [("H1 2025-11~2026-05", r.d<pd.Timestamp("2026-06-01")), ("H2 2026-06~2026-12", r.d>=pd.Timestamp("2026-06-01"))]:
    s=r[(r.gap<=-0.01)&m&r.r_hold_close.notna()]
    print(f"  {lab} n={len(s)} 均值{(s.r_hold_close-FEE).mean()*100:>6.2f}% 中位{(s.r_hold_close-FEE).median()*100:>6.2f}% "
          f"胜率{((s.r_hold_close-FEE)>0).mean()*100:>4.1f}%")

print("\n=== Q. 容量（低开<=-1% 烂板，首5min）===")
lo = r[r.gap<=-0.01]
for q in [0.1,0.25,0.5,0.75]:
    v=lo.a935.quantile(q)/1e8
    print(f"  {int(q*100):>2}%分位 {v:5.2f}亿 -> 100万占{100/1e4/v*100:5.2f}% | 500万占{500/1e4/v*100:5.2f}% | 1000万占{1000/1e4/v*100:5.2f}%")
print("  开盘即涨停(买不到) %.2f%%" % ((lo.o935>=lo.prev_close*1.095).mean()*100))
print("  首5min成交<3000万 %.1f%% | 全天成交<1亿 %.1f%%" % ((lo.a935<3e7).mean()*100, ((lo.a935/lo.amt_share)<1e8).mean()*100))

print("\n=== R. 隔夜负溢价是否在扩大（拥挤的反向证据）===")
t = r.groupby("ym").agg(n=("r_night","size"), night=("r_night", lambda s: s.median()*100),
                        r935=("t935", lambda s: s.median()*100),
                        gap=("gap", lambda s: s.median()*100)).round(2)
print(t.to_string())

r.to_parquet(".pytest_tmp/rotten/t1z.parquet", index=False)
