# -*- coding: utf-8 -*-
"""跌停翘板回测(向量化版本)"""
import os
import glob
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
COST = 0.002


def limit_pct_vec(syms):
    codes = syms.str.split(".").str[0]
    lim = np.where(codes.str.startswith(("300", "301", "688", "689")), 0.20, 0.10)
    lim = np.where(codes.str.startswith(("8", "4")), 0.30, lim)
    return lim


def main():
    files = sorted(glob.glob(os.path.join(DATA, "kline_daily_enriched", "date=*", "part.parquet")))
    # 只保留涨停池区间前后扩展: 实际上需要全部近一年; 直接读近 300 个交易日(从2025-10起)
    files = files[-300:]
    dates = [f.split("date=")[1].split(os.sep)[0] for f in files]
    frames = {dates[i]: pd.read_parquet(f) for i, f in enumerate(files)}

    rows = []
    for i in range(1, len(dates) - 1):
        prev = frames[dates[i - 1]]
        cur = frames[dates[i]]
        nxt = frames[dates[i + 1]]
        m = cur.merge(prev[["symbol", "close"]], on="symbol", suffixes=("", "_prev"))
        m = m.merge(nxt[["symbol", "open"]], on="symbol", suffixes=("", "_next"))
        m["lim"] = limit_pct_vec(m["symbol"])
        m["limit_price"] = (m["close_prev"] * (1 - m["lim"])).round(2)
        touched = m[m["low"] <= m["limit_price"] + 0.001].copy()
        if len(touched) == 0:
            continue
        touched["sealed"] = touched["close"] <= touched["limit_price"] + 0.001
        touched["ret_next"] = touched["open_next"] / touched["limit_price"] - 1
        rows.append(touched[["symbol", "close_prev", "limit_price", "sealed",
                             "consecutive_limit_downs", "ret_next", "change_pct"]])
    r = pd.concat(rows, ignore_index=True)
    r["ret_next_net"] = r["ret_next"] - COST
    print(f"触及跌停样本: {len(r)} 只 (近 {len(dates)} 交易日)\n")

    print("=== 翘板成功 vs 失败 (跌停价买, 次日开盘卖) ===")
    for label, sub in [("翘板成功(收盘未封死)", r[~r["sealed"]]), ("翘板失败(收盘封死)", r[r["sealed"]])]:
        print(f"  {label:16s} n={len(sub):5d}  日均 {sub['ret_next'].mean()*100:+6.2f}%  "
              f"净 {sub['ret_next_net'].mean()*100:+6.2f}%  胜率 {(sub['ret_next']>0).mean()*100:5.1f}%")
    print()

    lift = r[~r["sealed"]]
    print("=== 按连续跌停天数分组(翘板成功样本) ===")
    for ld in sorted(lift["consecutive_limit_downs"].dropna().unique()):
        sub = lift[lift["consecutive_limit_downs"] == ld]
        if len(sub) < 8:
            continue
        print(f"  连跌{int(ld)}天翘板: n={len(sub):5d}  日均 {sub['ret_next'].mean()*100:+6.2f}%  "
              f"胜率 {(sub['ret_next']>0).mean()*100:5.1f}%")
    print()

    print(f"=== 无差别跌停价买入(不分翘板成败) ===")
    print(f"  日均 {r['ret_next'].mean()*100:+.2f}%  净 {r['ret_next_net'].mean()*100:+.2f}%  "
          f"胜率 {(r['ret_next']>0).mean()*100:.1f}%")

    r.to_csv(os.path.join(ROOT, "analysis", "_reversal_daily.csv"), index=False)
    print("\n已写 analysis/_reversal_daily.csv")


if __name__ == "__main__":
    main()
