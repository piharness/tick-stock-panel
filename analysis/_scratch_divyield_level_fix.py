"""Scratch: 修正股息率口径——把「滞后的实现分红收益率」改回「近 12 个月分红 / 当前点位」。

旧口径（错）：
    y_lag_t = (TR_t / TR_{t-252}) / (PR_t / PR_{t-252}) - 1
    分母是过去一年的价格，价格下跌不会让 y 抬升 => 「跌」与「股息率抬升」被人为解耦。

新口径（对应中证官方 股息率1）：
    gap_i = (TR_i/TR_{i-1} - 1) - (PR_i/PR_{i-1} - 1)     每日分红收益率
    D_t   = Σ_{i=t-251..t} gap_i * P_i                     近 12 个月分红（点位）
    y_t   = D_t / P_t                                      当前点位下的股息率
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DV = ROOT / "data" / ".scratch" / "divyield"


def build():
    pr = pd.read_parquet(DV / "000922_csindex_pr.parquet")[["日期", "收盘"]].rename(
        columns={"日期": "date", "收盘": "px"})
    tr = pd.read_parquet(DV / "H00922_csindex_tr.parquet")[["日期", "收盘"]].rename(
        columns={"日期": "date", "收盘": "tr"})
    for d in (pr, tr):
        d["date"] = pd.to_datetime(d["date"])
    m = pr.merge(tr, on="date").sort_values("date").reset_index(drop=True)
    m["gap"] = (m["tr"] / m["tr"].shift(1) - 1) - (m["px"] / m["px"].shift(1) - 1)
    m["div_pt"] = m["gap"] * m["px"]            # 当日分红折成点位
    m["D"] = m["div_pt"].rolling(252).sum()     # 近 12 个月分红（点位）
    m["y_lvl"] = m["D"] / m["px"] * 100         # 当前点位下的股息率
    m["y_lag"] = ((m["tr"] / m["tr"].shift(252)) / (m["px"] / m["px"].shift(252)) - 1) * 100
    return m.dropna(subset=["y_lvl"]).reset_index(drop=True)


def main():
    m = build()
    off = pd.read_parquet(DV / "000922_indicator.parquet")[["日期", "股息率1", "股息率2"]].rename(
        columns={"日期": "date"})
    off["date"] = pd.to_datetime(off["date"])
    c = m.merge(off, on="date", how="inner")
    c["e_lvl"] = c["y_lvl"] - c["股息率1"]
    c["e_lag"] = c["y_lag"] - c["股息率1"]
    print("== 与官方 股息率1 的逐日误差（近 20 个交易日）==")
    print(c[["date", "px", "y_lvl", "y_lag", "股息率1"]].round(2).tail(8).to_string(index=False))
    print(f"\n新口径 |误差| 中位 {c.e_lvl.abs().median():.3f}pp 最大 {c.e_lvl.abs().max():.3f}pp")
    print(f"旧口径 |误差| 中位 {c.e_lag.abs().median():.3f}pp 最大 {c.e_lag.abs().max():.3f}pp")

    # 两条口径对「跌 / 股息率抬升」的耦合程度
    m["dd60"] = (m["px"] / m["px"].rolling(60).max() - 1) * 100
    for col in ("y_lvl", "y_lag"):
        m["dy"] = m[col] - m[col].shift(60)
        s = m.dropna(subset=["dd60", "dy"])
        sl = s[s.dd60 <= -10]
        print(f"\n{col}: corr(60日回撤, 同期Δy) = {s.dd60.corr(s.dy):+.3f}；"
              f"回撤>10pct 时 Δy 中位 {sl.dy.median():+.2f}pp")

    # 阈值首次可达时间
    for thr in (5.5, 6.0):
        for col in ("y_lvl", "y_lag"):
            hit = m[m[col] >= thr]
            print(f"  {col} >= {thr}: 首次 {hit.date.min().date() if len(hit) else '无'}"
                  f" 占比 {(m[col] >= thr).mean() * 100:.1f}pct")

    m["yr"] = m["date"].dt.year
    print("\n== 年度中位（新口径 y_lvl）==")
    print(m.groupby("yr")["y_lvl"].agg(["median", "max"]).round(2).tail(14).to_string())
    m.to_parquet(DV / "yield_level.parquet", index=False)
    print("\nsaved", DV / "yield_level.parquet")


if __name__ == "__main__":
    main()
