"""Scratch: 「红利急跌」事件的后验是否被进攻板块自身位置调制。

对 A 臂（红利 60 日回撤 <= -10%，2005+，n=87）按事件发生时中证500 距 250 日高的距离分桶，
比较之后 60 日收益；并单独看「事件发生时进攻板块本身就在高位（距高 > -3%）」的样本。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
DV = ROOT / "data" / ".scratch" / "divyield"


def load_idx(sym):
    d = pd.read_parquet(IDX / f"{sym}.parquet")
    d["date"] = pd.to_datetime(d["date"])
    return d.sort_values("date").reset_index(drop=True)[["date", "close"]]


def build():
    pr = pd.read_parquet(DV / "000922_csindex_pr.parquet")[["日期", "收盘"]]
    tr = pd.read_parquet(DV / "H00922_csindex_tr.parquet")[["日期", "收盘"]]
    pr.columns = tr.columns = ["date", "close"]
    for d in (pr, tr):
        d["date"] = pd.to_datetime(d["date"])
    m = pr.merge(tr, on="date", suffixes=("_pr", "_tr")).sort_values("date").reset_index(drop=True)
    m["y"] = ((m["close_tr"] / m["close_tr"].shift(252))
              / (m["close_pr"] / m["close_pr"].shift(252)) - 1) * 100
    m = m.rename(columns={"close_pr": "red_px"}).dropna(subset=["y"]).reset_index(drop=True)
    m["dd60"] = (m["red_px"] / m["red_px"].rolling(60).max() - 1) * 100
    m["dd20"] = (m["red_px"] / m["red_px"].rolling(20).max() - 1) * 100
    return m


def main():
    m = build()
    o = load_idx("000905.SH")
    o["hi250"] = o["close"].rolling(250).max()

    mask = m["dd60"] <= -10
    ev, last = [], -10**9
    for i in np.flatnonzero(mask):
        if i - last < 20:
            continue
        ev.append(i)
        last = i

    rows = []
    for i in ev:
        t = m["date"].iloc[i]
        oi = int(np.searchsorted(o["date"].values, np.datetime64(t), side="left"))
        if oi >= len(o):
            continue
        dd250 = (o["close"].iloc[oi] / o["hi250"].iloc[oi] - 1) * 100
        seg = o.iloc[oi: min(oi + 250, len(o))]
        pk = int(seg["close"].values.argmax())
        rows.append(dict(
            date=t, dd250=dd250, y=m["y"].iloc[i],
            r20=(o["close"].iloc[min(oi + 20, len(o) - 1)] / o["close"].iloc[oi] - 1) * 100,
            r60=(o["close"].iloc[min(oi + 60, len(o) - 1)] / o["close"].iloc[oi] - 1) * 100,
            r120=(o["close"].iloc[min(oi + 120, len(o) - 1)] / o["close"].iloc[oi] - 1) * 100,
            dtp=pk,
        ))
    d = pd.DataFrame(rows)
    d["bucket"] = pd.cut(d["dd250"], [-100, -20, -10, -3, 0.1],
                         labels=["距高<=-20%", "-20~-10%", "-10~-3%", "-3~0%"])

    print("A 臂 n=%d，按事件时中证500 距 250 日高分桶（前向收益中位数）\n" % len(d))
    g = d.groupby("bucket", observed=True).agg(
        n=("date", "size"), r20=("r20", "median"), r60=("r60", "median"), r120=("r120", "median"),
        up60=("r60", lambda s: (s > 0).mean()), dtp=("dtp", "median"))
    g[["r20", "r60", "r120"]] = g[["r20", "r60", "r120"]].round(1)
    g["up60"] = (g["up60"] * 100).round(0)
    print(g.to_string())

    print("\n事件时进攻板块就在高位（距高 > -3%）的全部样本：")
    hi = d[d["dd250"] > -3].sort_values("date")
    print(hi[["date", "dd250", "y", "r20", "r60", "r120", "dtp"]].round(1).to_string(index=False))
    print("\n其中同时股息率>=5.5 的：")
    print(hi[hi["y"] >= 5.5][["date", "dd250", "y", "r20", "r60", "r120", "dtp"]].round(1).to_string(index=False))

    print("\n相关性（事件时距高 vs 之后 60 日收益）：Spearman %.2f"
          % d[["dd250", "r60"]].corr(method="spearman").iloc[0, 1])

    # 反面：红利 20 日急跌 >10% 的次数（不设股息率）
    c20, last = 0, -10**9
    for i in np.flatnonzero(m["dd20"] <= -10):
        if i - last < 20:
            continue
        c20 += 1
        last = i
    print("\n红利 20 日回撤超过 10%pct 的独立次数（22 年）：{}；60 日口径：{}".format(c20, len(d)))
    print("股息率不低于 5.5pct 的交易日占比：{:.1f}pct（首次 {}）".format(
        (m["y"] >= 5.5).mean() * 100, m.loc[m["y"] >= 5.5, "date"].min().date()))

    # B 臂在另外两个进攻代理上的表现
    print("\nB 臂（回撤>10% 且 y>=5.5，2019+）在创业板指 / 中证1000 上：")
    for sym, nm in [("399006.SZ", "创业板指"), ("000852.SH", "中证1000")]:
        q = load_idx(sym)
        q["hi250"] = q["close"].rolling(250).max()
        ev_b = [t for t in d["date"] if m.loc[m["date"] == t, "y"].iloc[0] >= 5.5 and t >= pd.Timestamp("2019-01-01")]
        vals = []
        for t in ev_b:
            qi = int(np.searchsorted(q["date"].values, np.datetime64(t), side="left"))
            if qi >= len(q):
                continue
            seg = q.iloc[qi: min(qi + 250, len(q))]
            pk = int(seg["close"].values.argmax())
            vals.append((str(t.date()), round((q["close"].iloc[qi] / q["hi250"].iloc[qi] - 1) * 100, 1),
                         round((q["close"].iloc[min(qi + 60, len(q) - 1)] / q["close"].iloc[qi] - 1) * 100, 1),
                         round((q["close"].iloc[min(qi + 120, len(q) - 1)] / q["close"].iloc[qi] - 1) * 100, 1),
                         pk, round((seg["close"].iloc[pk] / q["close"].iloc[qi] - 1) * 100, 1)))
        print(nm, ("n=%d" % len(vals)))
        for v in vals:
            print("   date %s 距高 %s%% r60 %s%% r120 %s%% 峰距 %d 日 到峰 %s%%" % v)


if __name__ == "__main__":
    main()
