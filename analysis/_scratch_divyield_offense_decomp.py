"""Scratch: 拆解「红利急跌」与「股息率高位」各自的边际信息，按生命周期轮次分批。

四臂（均以中证500 为进攻板块代理）：
  A 红利 60 日回撤 <= -10%（不看股息率）         2005+ 全样本
  B 红利 60 日回撤 <= -10% 且 股息率 >= 5.5     2019+（阈值才可能出现）
  C 红利 60 日回撤 <= -10% 且 股息率 <  5.5     2005+ 全样本（对照）
  D 股息率 >= 5.5 单独成立                      2019+

另给「同一轮上行段内」的中证500 前瞻收益基准，避免拿全样本均值和条件样本比。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
DV = ROOT / "data" / ".scratch" / "divyield"
LIFE = ROOT / "data" / ".scratch" / "analog" / "lifecycle.json"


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
    return m


def rounds():
    j = json.loads(LIFE.read_text(encoding="utf-8"))
    out = []
    for k, c in enumerate(j["cycles"]):
        out.append(dict(no=k, low=pd.Timestamp(c["low"]), high=pd.Timestamp(c["high"]),
                        low2=pd.Timestamp(c["low2"]), cur=False))
    c = j["current"]
    out.append(dict(no=11, low=pd.Timestamp(c["low"]), high=pd.Timestamp(c["high"]), low2=None, cur=True))
    return out


def fwd(o, oi, h):
    j = min(oi + h, len(o) - 1)
    return (o["close"].iloc[j] / o["close"].iloc[oi] - 1) * 100


def summarize(name, ev, o):
    if not ev:
        print(f"{name:48s} n=0")
        return
    tgt = {"20": [], "60": [], "120": []}
    dd, dtp, topk, post = [], [], [], []
    for t in ev:
        oi = int(np.searchsorted(o["date"].values, np.datetime64(t), side="left"))
        if oi >= len(o):
            continue
        for h in (20, 60, 120):
            tgt[str(h)].append(fwd(o, oi, h))
        hi = o["close"].iloc[max(0, oi - 250): oi + 1].max()
        dd.append((o["close"].iloc[oi] / hi - 1) * 100)
        seg = o.iloc[oi: min(oi + 250, len(o))]
        pk = int(seg["close"].values.argmax())
        dtp.append(pk)
        topk.append((seg["close"].iloc[pk] / o["close"].iloc[oi] - 1) * 100)
        ps = o.iloc[oi + pk: min(oi + pk + 60, len(o))]
        post.append((ps["close"].iloc[-1] / ps["close"].iloc[0] - 1) * 100 if len(ps) > 2 else np.nan)
    def med(x):
        x = [v for v in x if not (isinstance(v, float) and np.isnan(v))]
        return np.median(x) if x else np.nan
    print(f"{name:48s} n={len(ev):2d} | ret20 {med(tgt['20']):6.1f} ret60 {med(tgt['60']):6.1f} "
          f"ret120 {med(tgt['120']):6.1f} | 上涨占比60d {np.mean(np.array(tgt['60']) > 0):.0%} | "
          f"事件时距250日高 {med(dd):5.1f} | 到下一峰 {med(topk):5.1f} | 峰距 {med(dtp):4.0f}日 | "
          f"峰后60d {med(post):5.1f}")


def main():
    m = build()
    rd = rounds()
    o = load_idx("000905.SH")
    o["hi250"] = o["close"].rolling(250).max()

    m["dd60"] = (m["red_px"] / m["red_px"].rolling(60).max() - 1) * 100
    m["dd20"] = (m["red_px"] / m["red_px"].rolling(20).max() - 1) * 100

    def events(mask, cooldown=20):
        ev, last = [], -10**9
        for i in np.flatnonzero(mask):
            if i - last < cooldown:
                continue
            ev.append(m["date"].iloc[i])
            last = i
        return ev

    dd = m["dd60"] <= -10
    y55 = m["y"] >= 5.5
    post19 = m["date"] >= "2019-01-01"

    print("窗口 2005-01..2026-12，进攻=中证500，前向收益为中位数\n")
    summarize("A 红利60日回撤>10%（全样本）", events(dd), o)
    summarize("A' 同上，仅2019+", events(dd & post19), o)
    summarize("B 回撤>10% 且 y>=5.5（2019+）", events(dd & y55 & post19), o)
    summarize("C 回撤>10% 且 y<5.5（全样本）", events(dd & ~y55), o)
    summarize("D y>=5.5 单独（2019+）", events(y55 & post19), o)
    print()
    # 严格 20 日口径
    summarize("E 红利20日回撤>10% 且 y>=5.5", events(m["dd20"] <= -10, 20) and
              events((m["dd20"] <= -10) & y55), o)

    # 各轮上行段的基准（中证500 任意日的前向收益）
    print("\n-- 各轮上行段内，中证500 任意交易日前向收益基准 --")
    for r in rd:
        seg = o[(o["date"] >= r["low"]) & (o["date"] <= r["high"])]
        if len(seg) < 40:
            continue
        vals = {h: [] for h in (20, 60, 120)}
        for i in range(0, len(seg)):
            oi = int(np.searchsorted(o["date"].values, np.datetime64(seg["date"].iloc[i]), side="left"))
            for h in vals:
                vals[h].append(fwd(o, oi, h))
        print(f"轮{r['no']:2d} {r['low'].date()}~{r['high'].date()} 上行段 n={len(seg):4d} "
              f"ret60 med {np.median(vals[60]):6.1f} 上涨占比 {np.mean(np.array(vals[60]) > 0):.0%}")

    # 当前事件的后续（截至 2026-12-11）
    print("\n-- 2026-06-24 / 06-26 事件之后，各指数实际走势 --")
    for sym, nm in [("000905.SH", "中证500"), ("399006.SZ", "创业板指"), ("000852.SH", "中证1000")]:
        d = load_idx(sym)
        i0 = int(np.searchsorted(d["date"].values, np.datetime64("2026-06-24"), side="left"))
        i1 = len(d) - 1
        seg = d.iloc[i0:i1 + 1]
        pk = int(seg["close"].values.argmax())
        print(f"{nm:6s} 事件日 {d['date'].iloc[i0].date()} {d['close'].iloc[i0]:.0f} -> "
              f"最新 {d['close'].iloc[-1]:.0f} ({(d['close'].iloc[-1]/d['close'].iloc[i0]-1)*100:+.1f}%) | "
              f"区间峰值 {seg['close'].iloc[pk]:.0f} @{seg['date'].iloc[pk].date()} (+{(seg['close'].iloc[pk]/d['close'].iloc[i0]-1)*100:.1f}%) "
              f"| 距峰 {(d['close'].iloc[-1]/seg['close'].iloc[pk]-1)*100:+.1f}%")


if __name__ == "__main__":
    main()
