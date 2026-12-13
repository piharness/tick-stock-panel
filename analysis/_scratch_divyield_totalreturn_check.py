"""Scratch: 用全收益口径重算——「红利急跌 + 股息率抬升」对红利自己是不是买点，以及风格价差。

修正上一轮的两个口径问题：
  1) 用价格指数比风格价差，漏掉红利每年 4~6% 的分红；
  2) 把「股息率抬升 = 比价优势消失」当结论，但价格跌会推高股息率，比价是变便宜。

三个问题：
  Q1 红利急跌（60 日回撤 >10%）之后，红利全收益 20/60/120/250 日表现 vs 自身无条件基准
  Q2 股息率高（>=5.5% 绝对 / >=3 年 90 分位）时，红利全收益的前向表现
  Q3 急跌之后中证500 全收益 - 红利全收益 的价差（正确口径）
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
DV = ROOT / "data" / ".scratch" / "divyield"


def red_yield():
    pr = pd.read_parquet(DV / "000922_csindex_pr.parquet")[["日期", "收盘"]]
    tr = pd.read_parquet(DV / "H00922_csindex_tr.parquet")[["日期", "收盘"]]
    pr.columns = tr.columns = ["date", "close"]
    for d in (pr, tr):
        d["date"] = pd.to_datetime(d["date"])
    m = pr.merge(tr, on="date", suffixes=("_pr", "_tr")).sort_values("date").reset_index(drop=True)
    m["y"] = ((m["close_tr"] / m["close_tr"].shift(252))
              / (m["close_pr"] / m["close_pr"].shift(252)) - 1) * 100
    return m.rename(columns={"close_pr": "red_px", "close_tr": "red_tr"}).dropna(subset=["y"]).reset_index(drop=True)


def zz500_tr():
    d = pd.read_parquet(DV / "H00905_csindex_tr.parquet")
    d.columns = ["date", "zz500_tr"]
    d["date"] = pd.to_datetime(d["date"])
    return d.sort_values("date").reset_index(drop=True)


def fwd(v, i, h):
    j = min(i + h, len(v) - 1)
    return (v[j] / v[i] - 1) * 100


def stat(v, idxs, h):
    # 只保留前向窗口完整的事件：i+h 必须落在样本内，否则最近的事件会被截断成短窗口
    vals = np.array([(v[i + h] / v[i] - 1) * 100 for i in idxs if i + h < len(v)])
    if not len(vals):
        return None
    return len(vals), float(np.median(vals)), float(np.mean(vals)), float((vals > 0).mean() * 100)


def main():
    m = red_yield()
    z = zz500_tr()
    m = m.merge(z, on="date", how="left")
    m = m.dropna(subset=["zz500_tr"]).reset_index(drop=True)
    m["dd60"] = (m["red_px"] / m["red_px"].rolling(60).max() - 1) * 100
    m["y_q90"] = m["y"].rolling(750, min_periods=250).quantile(0.90)
    m["y_q80"] = m["y"].rolling(750, min_periods=250).quantile(0.80)

    ev, last = [], -10**9
    for i in np.flatnonzero(m["dd60"] <= -10):
        if i - last < 20:
            continue
        ev.append(i)
        last = i

    red, z5 = m["red_tr"].values, m["zz500_tr"].values

    print(f"== Q1 红利急跌（60日回撤>10pct，n={len(ev)}）之后，红利全收益 vs 无条件 ==")
    print("   无条件基准用同一区间全部交易日")
    for h in (20, 60, 120, 250):
        a = stat(red, ev, h)
        b = stat(red, range(len(m) - h - 1), h)
        print(f"   {h:3d}日：事件后 n={a[0]:3d} 中位 {a[1]:+5.1f}% 均值 {a[2]:+5.1f}% 上涨 {a[3]:.0f}%"
              f" | 无条件 中位 {b[1]:+5.1f}% 上涨 {b[3]:.0f}%")

    print("\n== Q2 股息率高的时候，红利全收益的前向表现 ==")
    for nm, mask in [("y>=5.5%", m["y"] >= 5.5),
                     ("y>=3年90分位", m["y"] >= m["y_q90"]),
                     ("y>=3年80分位", m["y"] >= m["y_q80"])]:
        idxs = list(np.flatnonzero(mask.fillna(False)))
        # 去重：60 个交易日冷却，避免同一段重复计数
        ded, last = [], -10**9
        for i in idxs:
            if i - last < 60:
                continue
            ded.append(i)
            last = i
        out = []
        for h in (20, 60, 120, 250):
            s = stat(red, ded, h)
            out.append(f"{h}日 中位{s[1]:+.1f}%/上涨{s[3]:.0f}%" if s else "")
        print(f"   {nm:14s} n={len(ded):3d} | " + " | ".join(out))

    print("\n== Q2b 其中「急跌 + 高股息率(3年90分位)」同时成立时，红利全收益 ==")
    joint = [i for i in ev if (not np.isnan(m["y_q90"].iloc[i])) and m["y"].iloc[i] >= m["y_q90"].iloc[i]]
    for h in (20, 60, 120, 250):
        s = stat(red, joint, h)
        b = stat(red, range(len(m) - h - 1), h)
        print(f"   {h:3d}日：n={s[0]:2d} 中位 {s[1]:+5.1f}% 均值 {s[2]:+5.1f}% 上涨 {s[3]:.0f}% | 无条件 {b[1]:+5.1f}%/{b[3]:.0f}%")

    print("\n== Q3 急跌之后 中证500全收益 - 红利全收益 的价差 ==")
    for h in (60, 120, 250):
        ok = [i for i in ev if i + h < len(m)]
        sp_tr = np.array([(z5[i + h] / z5[i] - red[i + h] / red[i]) * 100 for i in ok])
        sp_px = np.array([(m["zz500_tr"].values[i + h] / m["zz500_tr"].values[i]
                           - m["red_px"].values[i + h] / m["red_px"].values[i]) * 100 for i in ok])
        print(f"      （n={len(ok)}，剔除窗口不完整的事件）")
        print(f"   {h:3d}日：全收益价差 中位 {np.median(sp_tr):+5.1f}pp 胜率 {(sp_tr > 0).mean() * 100:.0f}%"
              f" | 旧（价格指数）中位 {np.median(sp_px):+5.1f}pp 胜率 {(sp_px > 0).mean() * 100:.0f}%")

    print("\n== Q4 红利自身长期年化 ==")
    n = len(m)
    yrs = (m["date"].iloc[-1] - m["date"].iloc[0]).days / 365.25
    print(f"   红利全收益 2005-2026 年化 {((red[-1] / red[0]) ** (1 / yrs) - 1) * 100:.1f}%"
          f" | 价格指数年化 {((m['red_px'].iloc[-1] / m['red_px'].iloc[0]) ** (1 / yrs) - 1) * 100:.1f}%")
    print(f"   中证500全收益 年化 {((z5[-1] / z5[0]) ** (1 / yrs) - 1) * 100:.1f}%")


if __name__ == "__main__":
    main()
