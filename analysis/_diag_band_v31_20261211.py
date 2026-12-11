"""Band strategy v3.1: sell-first, NO per-lot stop, inventory floor, level dedupe.

What the trace showed: with a 3% stop, 74 of 103 lots stopped out at -3% and only 29
took +1%. The stop converts a paper underweight into a realised loss, which is exactly
what the 倒T design says not to do ("被套就等"). Risk must be controlled by
  (a) an inventory floor (never sell more than 60% of the base),
  (b) not re-selling the same level,
  (c) a regime gate that stops new sells when the market turns one-way.

Grid: gsell x k (rebuy discount) x lots x gate.
Output: data/.scratch/mm5/band_v31.json
"""
from __future__ import annotations

import itertools
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "mm5" / "band_v31.json"
FEE = 0.0002
MIN_FRAC, SLICE, MAX_LOTS = 0.40, 0.20, 3

ETFS = {"512400.SH": "有色", "515220.SH": "煤炭", "510300.SH": "沪深300",
        "510500.SH": "中证500", "159915.SZ": "创业板", "588000.SH": "科创50",
        "515450.SH": "红利低波", "512200.SH": "地产"}


def panel() -> pd.DataFrame:
    con = duckdb.connect()
    e = "read_parquet('data/kline_etf_enriched/date=*/part.parquet', union_by_name=True)"
    df = con.execute(
        f"select symbol,date,open,high,low,close from {e} where symbol in {tuple(ETFS)} order by symbol,date"
    ).df()
    df["date"] = pd.to_datetime(df["date"])
    return df


def er20(c):
    d = np.abs(np.diff(c, prepend=c[0]))
    s = pd.Series(d).rolling(20).sum().values
    out = np.where(s > 0, np.abs(c - np.roll(c, 20)) / s, np.nan)
    out[:20] = np.nan
    return out


def run(g, gsell, k, N, gate, er_max=0.45):
    o, h, l, c = (g[x].values for x in ("open", "high", "low", "close"))
    n = len(g)
    ref = pd.Series(c).rolling(20).median().shift(1).values
    er = er20(c)
    px0 = o[0]
    shares, cash = 1.0 / px0, 0.0
    lots, equity, trades, expo = [], np.ones(n), [], []
    for i in range(1, n):
        r = ref[i]
        if np.isnan(r):
            equity[i] = cash + shares * c[i]
            continue
        level = round(r * (1 + gsell), 3)
        ok = (not gate) or (not np.isnan(er[i]) and er[i] <= er_max)
        inv = shares * c[i]
        dup = any(abs(lv - level) / level < gsell / 2 for _, lv, _ in lots)
        if ok and h[i] >= level and not dup and len(lots) < MAX_LOTS and inv - SLICE >= MIN_FRAC:
            qty = min(SLICE / level, shares * 0.999)
            shares -= qty
            cash += qty * level * (1 - FEE)
            lots.append([qty, level, i])
        keep = []
        for qty, sp, d0 in lots:
            if d0 >= i:
                keep.append([qty, sp, d0]); continue
            tp = round(sp * (1 - k), 3)
            fill = tp if l[i] <= tp else (c[i] if i - d0 >= N else None)
            if fill is None:
                keep.append([qty, sp, d0]); continue
            cost = qty * fill * (1 + FEE)
            if cost > cash:
                keep.append([qty, sp, d0]); continue
            cash -= cost
            shares += qty
            trades.append({"pnl": (sp - fill) / sp - 2 * FEE, "days": i - d0, "forced": i - d0 >= N})
        lots = keep
        equity[i] = cash + shares * c[i]
        expo.append(shares * c[i] / equity[i])
    eq = pd.Series(equity, index=g["date"].values)
    t = pd.DataFrame(trades)
    return {
        "total": float(eq.iloc[-1] - 1),
        "ann": float(eq.iloc[-1] ** (250 / n) - 1) if eq.iloc[-1] > 0 else -1.0,
        "mdd": float((eq / eq.cummax() - 1).min()),
        "bh": float(c[-1] / px0 - 1),
        "trades": int(len(t)),
        "per_trade": float(t["pnl"].mean()) if len(t) else 0.0,
        "days": float(t["days"].median()) if len(t) else 0.0,
        "forced": float(t["forced"].mean()) if len(t) else 0.0,
        "open_lots": len(lots),
        "expo": float(np.mean(expo)) if expo else 1.0,
        "alpha": float((eq.iloc[-1] - 1) - (np.mean(expo) if expo else 1.0) * (c[-1] / px0 - 1)),
        "eq": eq,
    }


def main():
    p = panel()
    grid = list(itertools.product([0.008, 0.010, 0.012, 0.015, 0.020],
                                  [0.003, 0.005, 0.008, 0.010, 0.015],
                                  [10, 20, 60], [False, True]))
    out, keep_eq = {}, {}
    print(f"{'carrier':8s} {'gs':>5s} {'k':>5s} {'N':>4s} {'gate':>5s} {'ann':>8s} {'mdd':>8s} {'tr':>4s} {'per':>7s} {'bh':>8s} {'alpha':>7s}")
    for sym, name in ETFS.items():
        g = p[p.symbol == sym].reset_index(drop=True)
        if len(g) < 120:
            continue
        rows = []
        for gs, k, N, gate in grid:
            r = run(g, gs, k, N, gate)
            eq = r.pop("eq")
            rows.append({**r, "gs": gs, "k": k, "N": N, "gate": gate})
            if False:
                keep_eq[(name, gs, k, N, gate)] = eq
        df = pd.DataFrame(rows)
        cand = df[(df.trades >= 10) & (df.alpha > 0)]
        if cand.empty:
            cand = df.sort_values("alpha", ascending=False).head(1)
        best = cand.sort_values("alpha", ascending=False).iloc[0]
        out[name] = df.to_dict("records")
        print(f"{name:8s} {best['gs']:5.1%} {best['k']:5.1%} {int(best['N']):4d} {str(best['gate']):>5s} "
              f"{best['ann']:+8.1%} {best['mdd']:+8.1%} {int(best['trades']):4d} {best['per_trade']:+7.2%} "
              f"{best['bh']:+8.1%} {best['alpha']:+7.1%} expo={best['expo']:.0%}")
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("\nwrote", OUT)


if __name__ == "__main__":
    main()
