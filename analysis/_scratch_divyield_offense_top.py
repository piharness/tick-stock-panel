"""Scratch: 中证红利「急跌 + 股息率回到 5.5%」是否是进攻板块见顶信号。

数据
  000922  中证红利价格指数（中证官网，2004-12-31 起）
  H00922  中证红利全收益指数（同上）
  -> 滚动 12 个月股息率 y_t = (TR_t/TR_{t-252}) / (PR_t/PR_{t-252}) - 1
     与官方 indicator.xls 最近 20 日股息率1 对齐验证（误差 <0.1pp）

轮次
  data/.scratch/analog/lifecycle.json 的 11 个上证 ZigZag(25%) 轮回

事件
  条件 A：红利 20 日回撤 <= -10%（可换成 10/60 日）
  条件 B：股息率 >= 5.5（绝对）或 >= 滚动 3 年 90 分位（相对）
  二者同时成立即事件，20 个交易日冷却去重

产出
  data/.scratch/divyield/events.json + 控制台表
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
DV = ROOT / "data" / ".scratch" / "divyield"
LIFE = ROOT / "data" / ".scratch" / "analog" / "lifecycle.json"

RED = "000922.SH"
OFFENSE = {"中证500": "000905.SH", "创业板指": "399006.SZ", "中证1000": "000852.SH"}


def load_idx(sym):
    p = IDX / f"{sym}.parquet"
    d = pd.read_parquet(p)
    d["date"] = pd.to_datetime(d["date"])
    return d.sort_values("date").reset_index(drop=True)[["date", "close"]]


def build_yield():
    pr = pd.read_parquet(DV / "000922_csindex_pr.parquet")[["日期", "收盘"]]
    tr = pd.read_parquet(DV / "H00922_csindex_tr.parquet")[["日期", "收盘"]]
    pr.columns = tr.columns = ["date", "close"]
    pr["date"] = pd.to_datetime(pr["date"])
    tr["date"] = pd.to_datetime(tr["date"])
    m = pr.merge(tr, on="date", suffixes=("_pr", "_tr")).sort_values("date")
    m = m.reset_index(drop=True)
    m["y"] = ((m["close_tr"] / m["close_tr"].shift(252))
              / (m["close_pr"] / m["close_pr"].shift(252)) - 1) * 100
    m["y60"] = ((m["close_tr"] / m["close_tr"].shift(60))
                / (m["close_pr"] / m["close_pr"].shift(60)) - 1) * 100
    return m.rename(columns={"close_pr": "red_px"})


def zigzag_rounds():
    j = json.loads(LIFE.read_text(encoding="utf-8"))
    out = []
    for k, c in enumerate(j["cycles"]):
        out.append({
            "no": k,
            "low": pd.Timestamp(c["low"]), "high": pd.Timestamp(c["high"]),
            "low2": pd.Timestamp(c["low2"]),
            "up_ret": c["up_ret"], "dn_ret": c["dn_ret"],
            "cur": False,
        })
    cur = j["current"]
    out.append({
        "no": 11, "low": pd.Timestamp(cur["low"]), "high": pd.Timestamp(cur["high"]),
        "low2": None, "up_ret": cur.get("up_ret"), "dn_ret": None, "cur": True,
    })
    return out


def phase_of(rounds, t):
    for r in rounds:
        if r["low"] <= t <= r["high"]:
            return r, "上行段"
        if r["low2"] is not None and r["high"] < t <= r["low2"]:
            return r, "下行段"
        if r["cur"] and t > r["high"]:
            return r, "下行段(进行中)"
    return None, "轮外"


def detect(px, cond_dd, cond_y, cooldown=20):
    ev = []
    last = -10**9
    for i in range(len(px)):
        if not (cond_dd(px, i) and cond_y(px, i)):
            continue
        if i - last < cooldown:
            continue
        ev.append(i)
        last = i
    return ev


def main(dd_win=20, dd_thr=-10.0, y_thr=5.5, y_quant=None, label=""):
    red = build_yield()
    red = red.dropna(subset=["y"]).reset_index(drop=True)
    red["dd20"] = red["red_px"] / red["red_px"].rolling(dd_win).max() - 1
    red["dd20"] *= 100
    if y_quant is not None:
        red["y_thr"] = red["y"].rolling(y_quant, min_periods=250).quantile(0.90)
    else:
        red["y_thr"] = y_thr

    rounds = zigzag_rounds()
    off = {k: load_idx(v) for k, v in OFFENSE.items()}
    off_primary = off["中证500"]
    off_primary["hi250"] = off_primary["close"].rolling(250).max()
    off_primary["dd250"] = off_primary["close"] / off_primary["hi250"] - 1

    def cond_dd(d, i):
        return d["dd20"].iloc[i] <= dd_thr

    def cond_y(d, i):
        thr = d["y_thr"].iloc[i]
        return (not np.isnan(thr)) and d["y"].iloc[i] >= thr

    idxs = detect(red, cond_dd, cond_y)
    rows = []
    for i in idxs:
        t = red["date"].iloc[i]
        r, ph = phase_of(rounds, t)
        o = off_primary
        oi = np.searchsorted(o["date"].values, np.datetime64(t), side="left")
        if oi >= len(o):
            continue
        fwd = {}
        for h in (20, 60, 120):
            j = min(oi + h, len(o) - 1)
            fwd[h] = (o["close"].iloc[j] / o["close"].iloc[oi] - 1) * 100
        seg = o.iloc[oi: min(oi + 250, len(o))]
        pk_i = int(seg["close"].values.argmax())
        pk_date = seg["date"].iloc[pk_i]
        post = o.iloc[oi + pk_i: min(oi + pk_i + 60, len(o))]
        rows.append({
            "date": str(t.date()), "round": r["no"] if r else None, "phase": ph,
            "red_dd20": round(red["dd20"].iloc[i], 1),
            "y": round(red["y"].iloc[i], 2), "y_thr": round(red["y_thr"].iloc[i], 2) if not np.isnan(red["y_thr"].iloc[i]) else None,
            "off_dd250": round(o["dd250"].iloc[oi] * 100, 1),
            "off_ret20": round(fwd[20], 1), "off_ret60": round(fwd[60], 1), "off_ret120": round(fwd[120], 1),
            "days_to_pk": pk_i, "off_to_pk": round((o["close"].iloc[oi + pk_i] / o["close"].iloc[oi] - 1) * 100, 1),
            "pk_dd60": round((post["close"].iloc[-1] / post["close"].iloc[0] - 1) * 100, 1) if len(post) > 1 else None,
        })

    print(f"=== {label} dd_win={dd_win} dd<={dd_thr} y>={y_thr if y_quant is None else f'q90({y_quant})'} ===")
    print(f"事件数 {len(rows)}")
    if rows:
        df = pd.DataFrame(rows)
        print(df.to_string(index=False))
        print("\n-- 按轮次 --")
        g = df.groupby(["round", "phase"]).agg(
            n=("date", "size"), ret60=("off_ret60", "median"), ret120=("off_ret120", "median"),
            pk_share_60d=("days_to_pk", lambda s: round((s <= 60).mean(), 2)),
        )
        print(g.to_string())
        print("\n-- 汇总 --")
        print("ret20 med %.1f pos %d/%d" % (df.off_ret20.median(), (df.off_ret20 > 0).sum(), len(df)))
        print("ret60 med %.1f pos %d/%d" % (df.off_ret60.median(), (df.off_ret60 > 0).sum(), len(df)))
        print("ret120 med %.1f pos %d/%d" % (df.off_ret120.median(), (df.off_ret120 > 0).sum(), len(df)))
        print("off_dd250 med %.1f  (<=-10%% 占比 %.2f)" % (df.off_dd250.median(), (df.off_dd250 <= -10).mean()))
        print("to_pk med %.1f | days_to_pk med %.0f | pk_dd60 med %s"
              % (df.off_to_pk.median(), df.days_to_pk.median(), df.pk_dd60.median()))
        return df
    return None


if __name__ == "__main__":
    main(label="绝对阈值 5.5%")
    print()
    main(dd_win=60, label="敏感性：60 日回撤")
    print()
    main(dd_win=10, label="敏感性：10 日回撤")
    print()
    main(y_quant=750, label="相对阈值：股息率 >= 滚动3年90分位")
