"""Walk-forward on the base-rotation convention (the one retail 底仓做T actually uses).

Convention B from _diag_conventions_20261211.py: T+1 limits sales to yesterday's holding,
so with a 25% base you may sell 25% intraday against a tier bought the same morning.
That is the only convention under which the structure has any edge at all; convention A
(tier must be held overnight) is negative everywhere.

Grid: s x gap x stop x entry, 6 carriers. Split P1/P2, report configs positive in both.
Output: data/.scratch/mm5/wf_convB.json
"""
from __future__ import annotations

import itertools
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "mm5" / "wf_convB.json"
TICK, FEE, BASE = 0.001, 0.0002, 0.25

ETFS = {"512400.SH": "有色", "515220.SH": "煤炭", "510300.SH": "沪深300",
        "159915.SZ": "创业板", "515450.SH": "红利低波", "588000.SH": "科创50"}


def panel() -> pd.DataFrame:
    con = duckdb.connect()
    e = "read_parquet('data/kline_etf_enriched/date=*/part.parquet', union_by_name=True)"
    df = con.execute(
        f"select symbol,date,open,high,low,close from {e} where symbol in {tuple(ETFS)} order by symbol,date"
    ).df()
    df["date"] = pd.to_datetime(df["date"])
    return df


def book(g: pd.DataFrame, s: float, gap: float, stop: int, entry: str, d_entry: float = 0.005):
    o, h, l, c = (g[k].values for k in ("open", "high", "low", "close"))
    n = len(g)
    base_qty = BASE / o[0]
    cash = 0.75
    legs = []
    equity = np.ones(n)
    exp = []
    for i in range(1, n):
        sellable = base_qty + sum(lg[0] for lg in legs)
        if len(legs) < 3 and cash >= BASE * 0.99:
            if entry == "time":
                px = o[i]
            else:
                px = round(c[i - 1] * (1 - d_entry), 3)
                px = px if l[i] <= px - TICK else None
            if px:
                fee = TICK / px if entry == "time" else 0.0
                qty = min(BASE, cash) / (px * (1 + fee))
                if qty * px * (1 + fee) <= cash:
                    cash -= qty * px * (1 + fee)
                    legs.append([qty, px, i])
        keep = []
        for qty, cp, idx in legs:
            if sellable > 1e-9 and h[i] >= cp * (1 + s) + TICK:
                q = min(qty, sellable)
                cash += q * cp * (1 + s) * (1 - FEE)
                sellable -= q
                qty -= q
            if qty > 1e-9:
                keep.append([qty, cp, idx])
        legs = keep
        expired = [lg for lg in legs if i - lg[2] >= stop]
        if expired:
            for qty, cp, idx in expired:
                cash += qty * c[i] * (1 - FEE)
            legs = [lg for lg in legs if i - lg[2] < stop]
        equity[i] = cash + (base_qty + sum(lg[0] for lg in legs)) * c[i]
        exp.append((base_qty + sum(lg[0] for lg in legs)) * c[i] / equity[i])
    eq = pd.Series(equity, index=g["date"].values)
    return eq, np.array(exp), c


def main() -> None:
    p = panel()
    m1 = pd.Timestamp("2026-06-01")
    res = {}
    grid = list(itertools.product([0.010, 0.012, 0.015, 0.020, 0.025], [0.01, 0.02, 0.03, 0.04],
                                  [10, 20, 40], ["time", "bid"]))
    for sym, name in ETFS.items():
        g = p[p.symbol == sym].reset_index(drop=True)
        if len(g) < 120:
            continue
        res[name] = {}
        for s, gap, stop, entry in grid:
            eq, exp, c = book(g, s, gap, stop, entry)
            d = pd.Series(eq.values, index=pd.to_datetime(g["date"].values))
            p1, p2 = d[d.index < m1], d[d.index >= m1]
            if len(p1) < 60 or len(p2) < 60:
                continue
            r1 = p1.iloc[-1] / p1.iloc[0] - 1
            r2 = p2.iloc[-1] / p2.iloc[0] - 1
            bh1 = p1.iloc[-1] / p1.iloc[0] - 1  # replaced below
            b1 = c[: len(p1)][-1] / c[0] - 1
            b2 = c[len(p1) - 1 :][-1] / c[len(p1) - 1] - 1
            res[name][f"s{s:.3f}_g{gap:.2f}_h{stop}_{entry}"] = {
                "r1": r1, "r2": r2, "bh1": b1, "bh2": b2,
                "a1": r1 - float(exp[: len(p1)].mean()) * b1,
                "a2": r2 - float(exp[len(p1) - 1 :].mean()) * b2,
            }
    print(f"{'carrier':10s} {'config':26s} {'P1':>8s} {'P1_BH':>8s} {'P1_alpha':>9s} {'P2':>8s} {'P2_BH':>8s} {'P2_alpha':>9s}")
    best = {}
    for name, cfgs in res.items():
        cand = [(k, v) for k, v in cfgs.items() if v["a1"] > 0 and v["a2"] > 0]
        cand.sort(key=lambda kv: -min(kv[1]["a1"], kv[1]["a2"]))
        if not cand:
            top = max(cfgs.items(), key=lambda kv: kv[1]["a1"] + kv[1]["a2"])
            v = top[1]
            print(f"{name:10s} {top[0]:26s} {v['r1']:+8.1%} {v['bh1']:+8.1%} {v['a1']:+9.1%} "
                  f"{v['r2']:+8.1%} {v['bh2']:+8.1%} {v['a2']:+9.1%}   <- no config beats beta in both")
            continue
        for k, v in cand[:2]:
            print(f"{name:10s} {k:26s} {v['r1']:+8.1%} {v['bh1']:+8.1%} {v['a1']:+9.1%} "
                  f"{v['r2']:+8.1%} {v['bh2']:+8.1%} {v['a2']:+9.1%}")
        best[name] = cand[0]
    OUT.write_text(json.dumps({"best": {k: v[0] for k, v in best.items()},
                               "all": res}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nwrote", OUT)


if __name__ == "__main__":
    main()
