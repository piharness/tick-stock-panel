# -*- coding: utf-8 -*-
"""
首封时间 / 板高 → 次日溢价 的净成本读数
=========================================
页面 `/shortline-radar` 已把「首封时间带」画出来（members[].first_seal 的分布），
但只当「谁先到」的描述。这里给出它对应的、经全样本验证的次日溢价，
让前端把这条带升级成「有读数的刻度」。

口径（与页面同源：limit_up_pool 涨停池 + kline_daily_enriched 日K）：
  - 样本：涨停池 254 个交易日里「封住」的涨停票（收盘未炸板）
  - 剔一字板（散户买不进）
  - 买入价 = 涨停价（T 日收盘价，封住即涨停价）
  - 卖出 = T+1 开盘价
  - 收益 = T+1 open / T close - 1（毛读数，不含冲击成本，与 LU-3 同口径）

只产出「结构读数」，不产出买点：早封里最好的一部分（秒板 opens=0）恰恰买不进，
这正是容量锁。
"""
import os
import glob
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")


def _date_pool(p):
    return os.path.basename(p).replace("date=", "").replace(".parquet", "")


def _date_kline(p):
    return p.split("date=")[1].split(os.sep)[0]


def to_min(t):
    s = str(t).strip()
    if ":" in s:
        h, m = map(int, s.split(":"))
        return h * 60 + m
    return np.nan


def main():
    pool = {}
    for f in sorted(glob.glob(os.path.join(DATA, "limit_up_pool", "date=*.parquet"))):
        pool[_date_pool(f)] = pd.read_parquet(f)
    kfiles = sorted(glob.glob(os.path.join(DATA, "kline_daily_enriched", "date=*", "part.parquet")))
    kmap = {_date_kline(f): f for f in kfiles}
    kdates = sorted(kmap.keys())

    recs = []
    for i, d in enumerate(sorted(pool.keys())):
        if d not in kmap:
            continue
        di = kdates.index(d)
        if di + 1 >= len(kdates):
            continue
        nxt = pd.read_parquet(kmap[kdates[di + 1]])
        no = dict(zip(nxt["symbol"], nxt["open"]))
        curk = pd.read_parquet(kmap[d])
        cc = dict(zip(curk["symbol"], curk["close"]))
        sub = pool[d][pool[d]["limit_type"] != "一字板"]
        for _, r in sub.iterrows():
            s = r["symbol"]
            if s not in no or s not in cc or cc[s] <= 0:
                continue
            recs.append(dict(
                fs=to_min(r["first_seal"]),
                boards=int(r["boards"]),
                opens=int(r["opens"]),
                g=no[s] / cc[s] - 1,
            ))
    r = pd.DataFrame(recs).dropna(subset=["fs"])

    def line(label, sub):
        if len(sub) == 0:
            return f"{label}: 无样本"
        return (f"{label}: n={len(sub)} 日均 {sub['g'].mean()*100:+.2f}% "
                f"中位 {sub['g'].median()*100:+.2f}% 胜率 {(sub['g']>0).mean()*100:.1f}%")

    print(f"封住票(剔一字) 样本 {len(r)} 只\n")
    print("=== 首封时间分界 ===")
    print(line("早封  ≤10:00 (fs<=600)", r[r["fs"] <= 600]))
    print(line("午盘  10:00-14:00", r[(r["fs"] > 600) & (r["fs"] < 840)]))
    print(line("尾盘  ≥14:00 (fs>=840)", r[r["fs"] >= 840]))
    print()
    print("=== 板高（连板数） ===")
    for b in [1, 2, 3]:
        print(line(f"{b} 板", r[r["boards"] == b]))
    print(line("4 板以上", r[r["boards"] >= 4]))
    print()
    print("=== 容量锁的实盘证据：早封里最好的一部分买不进 ===")
    early = r[r["fs"] <= 600]
    print(line("早封 & 秒板(opens=0, 买不进)", early[early["opens"] == 0]))
    print(line("早封 & 可成交(opens>=1)", early[early["opens"] >= 1]))

    r.to_csv(os.path.join(ROOT, "analysis", "_seal_timing_edge.csv"), index=False)
    print("\n已写 analysis/_seal_timing_edge.csv")


if __name__ == "__main__":
    main()
