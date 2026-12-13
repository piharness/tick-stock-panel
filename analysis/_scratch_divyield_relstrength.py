"""Scratch: 红利急跌事件里，「进攻/防御相对强弱所处位置」能否区分顶部与底部。

对每一次红利 60 日回撤 >10%（20 日冷却，2005+），取事件日：
  p = 创业板指/中证红利 比值在滚动 750 个交易日内的分位（0~1）
再看进攻板块之后 60/120/250 日收益，按 p 分桶。
用途：检验「2026-06 那次之所以是顶，是因为成长/红利相对强弱已在极值」这一假设。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
DV = ROOT / "data" / ".scratch" / "divyield"

TECH = "399006.SZ"   # 创业板指（科技代理）
OFF = "000905.SH"    # 中证500


def load(sym, col="close"):
    d = pd.read_parquet(IDX / f"{sym}.parquet")
    d["date"] = pd.to_datetime(d["date"])
    return d.sort_values("date").reset_index(drop=True)[["date", col]].rename(columns={col: sym})


def red_yield():
    pr = pd.read_parquet(DV / "000922_csindex_pr.parquet")[["日期", "收盘"]]
    tr = pd.read_parquet(DV / "H00922_csindex_tr.parquet")[["日期", "收盘"]]
    pr.columns = tr.columns = ["date", "close"]
    for d in (pr, tr):
        d["date"] = pd.to_datetime(d["date"])
    m = pr.merge(tr, on="date", suffixes=("_pr", "_tr")).sort_values("date").reset_index(drop=True)
    m["y"] = ((m["close_tr"] / m["close_tr"].shift(252))
              / (m["close_pr"] / m["close_pr"].shift(252)) - 1) * 100
    return m.rename(columns={"close_pr": "red"}).dropna(subset=["y"]).reset_index(drop=True)


def fwd(s, i, h):
    j = min(i + h, len(s) - 1)
    return (s[j] / s[i] - 1) * 100


def main():
    r = red_yield()
    tech = load(TECH)
    off = load(OFF)
    m = r.merge(tech, on="date", how="left").merge(off, on="date", how="left")
    m[[TECH, OFF]] = m[[TECH, OFF]].ffill()
    m = m.dropna(subset=[TECH]).reset_index(drop=True)

    m["dd60"] = (m["red"] / m["red"].rolling(60).max() - 1) * 100
    m["ratio"] = m[TECH] / m["red"]
    m["p"] = m["ratio"].rolling(750, min_periods=250).apply(
        lambda w: (w.iloc[-1] > w.iloc[:-1]).mean(), raw=False)
    m["off_hi250"] = m[OFF].rolling(250).max()
    m["off_dd"] = (m[OFF] / m["off_hi250"] - 1) * 100

    ev, last = [], -10**9
    for i in np.flatnonzero(m["dd60"] <= -10):
        if i - last < 20:
            continue
        ev.append(i)
        last = i

    rows = []
    for i in ev:
        if i + 60 >= len(m):
            continue
        rows.append(dict(
            date=m["date"].iloc[i], p=m["p"].iloc[i], y=m["y"].iloc[i],
            off_dd=m["off_dd"].iloc[i],
            r60=fwd(m[OFF].values, i, 60), r120=fwd(m[OFF].values, i, 120),
            r250=fwd(m[OFF].values, i, 250),
            t60=fwd(m[TECH].values, i, 60), t120=fwd(m[TECH].values, i, 120),
        ))
    d = pd.DataFrame(rows).dropna(subset=["p"])
    d = d[d["date"] >= "2010-07-01"].reset_index(drop=True)  # 创业板指 2010-06 起

    print(f"红利急跌事件（2010-07 起，含同步的成长/红利分位）n={len(d)}")
    d["bucket"] = pd.cut(d["p"], [0, 0.3, 0.5, 0.7, 0.85, 1.0],
                         labels=["p<30%", "30-50%", "50-70%", "70-85%", "p>85%"])
    g = d.groupby("bucket", observed=True).agg(
        n=("date", "size"), off60=("r60", "median"), off120=("r120", "median"),
        off250=("r250", "median"), tech60=("t60", "median"), tech120=("t120", "median"),
        up_off60=("r60", lambda s: (s > 0).mean()), up_tech60=("t60", lambda s: (s > 0).mean()))
    print(g.round(1).to_string())
    print("\nSpearman(p, 中证500 之后120日) = %.2f | (p, 创业板指 之后120日) = %.2f"
          % (d[["p", "r120"]].corr(method="spearman").iloc[0, 1],
             d[["p", "t120"]].corr(method="spearman").iloc[0, 1]))

    print("\n-- 联合条件（含 y>=5.5）的事件在这个维度上的读数 --")
    j = d[d["y"] >= 5.5]
    print(j[["date", "p", "y", "off_dd", "r60", "r120", "t60", "t120"]].round(2).to_string(index=False))

    print("\n-- 高相对强弱（p>85%）且红利急跌的全部事件 --")
    hh = d[d["p"] > 0.85].sort_values("date")
    print(hh[["date", "p", "y", "off_dd", "r60", "r120", "r250", "t60", "t120"]].round(1).to_string(index=False))


    hi = d[d["p"] > 0.85]
    print("\n-- p>85% 组的前向分布 --")
    for c in ("r60", "r120", "t120"):
        print("%s 中位 %+.1f 均值 %+.1f 正 %d/%d" % (c, hi[c].median(), hi[c].mean(), (hi[c] > 0).sum(), len(hi)))
    print("跌的：" + ", ".join("%s %+.1f%%" % (x.date(), r) for x, r in zip(hi[hi.r120 < 0]["date"], hi[hi.r120 < 0]["r120"])))
    print("涨的：" + ", ".join("%s %+.1f%%" % (x.date(), r) for x, r in zip(hi[hi.r120 > 0]["date"], hi[hi.r120 > 0]["r120"])))


if __name__ == "__main__":
    main()
