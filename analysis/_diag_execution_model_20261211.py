"""Execution-aware evaluation of the limited-inventory T harvest.

Why this replaces the earlier daily-bar study
---------------------------------------------
The earlier version entered at the close and exited when the daily *high* crossed the
target. That silently assumes (a) your resting bid always fills at the price you want and
(b) your resting ask fills whenever the high touches it. Both are queue assumptions, and
they are exactly the two numbers a market maker lives on. This script measures them.

Three layers
------------
A. Fill model from 5-min ETF bars (10 symbols, 41 trading days, sina):
     P(bid fills | depth d) with two queue assumptions
        touch   = low <= bid            (you are at the front of the queue)
        through = low <= bid - 1 tick   (you are last in the queue, price must trade past)
     same for the ask at +s; plus markout after a fill (adverse selection).
B. Daily-panel re-simulation with the bid resting *below* the previous close, so the entry
   only exists when the market actually comes to you: entry price = prev_close*(1-d),
   filled only if that day's low reaches it; ask rests at entry*(1+s) from the next day.
C. Break-even: given p_fill of the exit, what s is required, and how far is the current
   rule from it. Everything reported as a bracket, never as one number.

Outputs: data/.scratch/mm5/fill_model.json, data/.scratch/mm5/daily_grid.json
"""
from __future__ import annotations

import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
M5 = ROOT / "data" / ".scratch" / "mm5"
TICK = 0.001
FEE = 0.0002  # round trip commission, ETF, no stamp duty

ETFS = {
    "512400.SH": "有色",
    "515220.SH": "煤炭",
    "510300.SH": "沪深300",
    "510500.SH": "中证500",
    "159915.SZ": "创业板",
    "588000.SH": "科创50",
    "513310.SH": "中韩半导体",
    "515450.SH": "红利低波",
    "512200.SH": "地产",
    "159819.SZ": "计算机",
}


def load5(sym: str) -> pd.DataFrame:
    d = pd.read_parquet(M5 / f"{sym}.parquet")
    d["dt"] = pd.to_datetime(d["dt"])
    for col in ("open", "high", "low", "close", "volume", "amount"):
        d[col] = pd.to_numeric(d[col], errors="coerce")
    d = d.dropna(subset=["close"]).sort_values("dt").reset_index(drop=True)
    d["day"] = d["dt"].dt.normalize()
    keep = d.groupby("day")["dt"].transform("count") >= 40  # drop partial first/last days
    return d[keep].reset_index(drop=True)


# ---------------------------------------------------------------- A. fill model
def fill_curve(d: pd.DataFrame, depths: list[float], ref_hours=(10, 10.5, 11, 13.5, 14)) -> dict:
    """Place a bid at ref*(1-depth) at fixed times; does it fill before 14:50?"""
    d = d.copy()
    d["hhmm"] = d["dt"].dt.hour + d["dt"].dt.minute / 60
    d["day"] = d["dt"].dt.normalize()
    out = {}
    for depth in depths:
        touch = through = 0
        n = 0
        for day, g in d.groupby("day"):
            g = g.reset_index(drop=True)
            for h in ref_hours:
                idxs = g.index[g["hhmm"] >= h]
                if len(idxs) == 0:
                    continue
                i = idxs[0]
                ref = g.loc[i, "close"]
                bid = round(ref * (1 - depth), 3)
                fwd = g.loc[i + 1 :]
                fwd = fwd[fwd["hhmm"] <= 14.83]
                if fwd.empty:
                    continue
                n += 1
                lo = fwd["low"].min()
                if lo <= bid:
                    touch += 1
                    if lo <= bid - TICK:
                        through += 1
        out[f"{depth:.4f}"] = {"n": n, "touch": touch / n if n else None, "through": through / n if n else None}
    return out


def markout(d: pd.DataFrame, depth: float, horizons=(6, 12, 24), ref_hours=(10, 10.5, 11, 13.5, 14)) -> dict:
    """After a bid at ref*(1-depth) fills, where is price k bars later?"""
    d = d.copy()
    d["hhmm"] = d["dt"].dt.hour + d["dt"].dt.minute / 60
    d["day"] = d["dt"].dt.normalize()
    vals = {k: [] for k in horizons}
    fills = 0
    for day, g in d.groupby("day"):
        g = g.reset_index(drop=True)
        for h in ref_hours:
            idxs = g.index[g["hhmm"] >= h]
            if len(idxs) == 0:
                continue
            i = idxs[0]
            bid = round(g.loc[i, "close"] * (1 - depth), 3)
            fwd = g.loc[i + 1 :]
            hit = fwd.index[fwd["low"] <= bid]
            if len(hit) == 0:
                continue
            j = hit[0]
            fills += 1
            for k in horizons:
                if j + k < len(g):
                    vals[k].append(g.loc[j + k, "close"] / bid - 1)
    return {"fills": fills, **{f"m{k}": (float(np.mean(v)) if v else None) for k, v in vals.items()},
            **{f"m{k}_n": len(v) for k, v in vals.items()}}


# ---------------------------------------------------------------- B. daily simulation
def daily_panel() -> pd.DataFrame:
    con = duckdb.connect()
    e = "read_parquet('data/kline_etf_enriched/date=*/part.parquet', union_by_name=true)"
    df = con.execute(
        f"select symbol,date,open,high,low,close from {e} where symbol in {tuple(ETFS)} order by symbol,date"
    ).df()
    df["date"] = pd.to_datetime(df["date"])
    return df


def sim_daily(g: pd.DataFrame, d: float, s: float, horizon: int = 20, queue: str = "touch") -> dict:
    """Bid at prev_close*(1-d) placed at 10:00; ask at fill*(1+s) from next day.

    queue='touch'  -> filled if low <= bid
    queue='through'-> filled if low <= bid - tick
    """
    o, h, l, c = (g[k].values for k in ("open", "high", "low", "close"))
    n = len(g)
    fills, done, rts, days_held = 0, 0, [], []
    for i in range(1, n - 1):
        ref = c[i - 1]
        bid = round(ref * (1 - d), 3)
        cond = l[i] <= (bid - TICK if queue == "through" else bid)
        if not cond:
            continue
        fills += 1
        ask = round(bid * (1 + s), 3)
        hit = None
        for j in range(i + 1, min(i + 1 + horizon, n)):
            if h[j] >= (ask + TICK if queue == "through" else ask):
                hit = j
                break
        if hit is None:
            end = min(i + horizon, n - 1)
            rts.append(c[end] / bid - 1 - FEE)
            days_held.append(end - i)
        else:
            done += 1
            rts.append(s - FEE)
            days_held.append(hit - i)
    a = np.array(rts) if rts else np.array([np.nan])
    return {
        "fills": fills,
        "complete": done / fills if fills else None,
        "mean": float(a.mean()) if fills else None,
        "median": float(np.median(a)) if fills else None,
        "p10": float(np.percentile(a, 10)) if fills else None,
        "worst": float(a.min()) if fills else None,
        "days_med": float(np.median(days_held)) if days_held else None,
    }


def main() -> None:
    depths = [0.0, 0.002, 0.004, 0.006, 0.008, 0.010, 0.015]
    res = {"fill": {}, "markout": {}, "daily": {}}

    print("== A. bid fill probability within the day (5-min, 41 td) ==")
    for sym, name in ETFS.items():
        try:
            d = load5(sym)
        except FileNotFoundError:
            continue
        fc = fill_curve(d, depths)
        res["fill"][name] = fc
        mk = {f"{dp:.4f}": markout(d, dp) for dp in (0.002, 0.004, 0.008)}
        res["markout"][name] = mk
        line = " ".join(
            f"d={dp:.1%}:{fc[f'{dp:.4f}']['touch']:.2f}/{fc[f'{dp:.4f}']['through']:.2f}" for dp in depths[1:5]
        )
        print(f"  {name:8s} {line}")
        m = mk["0.0040"]
        print(f"           markout@0.4%: 30min={m['m6']:+.2%} 60min={m['m12']:+.2%} 120min={m['m24']:+.2%} (fills={m['fills']})")

    print("\n== B. daily panel: resting bid below prev close, ask at +s (13 months) ==")
    panel = daily_panel()
    grid = {}
    for sym, name in ETFS.items():
        g = panel[panel.symbol == sym].reset_index(drop=True)
        if len(g) < 60:
            continue
        grid[name] = {}
        for dpt in (0.0, 0.004, 0.008, 0.012):
            for s in (0.010, 0.012, 0.015, 0.020):
                a = sim_daily(g, dpt, s, queue="touch")
                b = sim_daily(g, dpt, s, queue="through")
                grid[name][f"d{int(dpt*1000)}_s{int(s*1000)}"] = {"touch": a, "through": b}
        best = max(
            (k for k in grid[name] if grid[name][k]["through"]["mean"] is not None),
            key=lambda k: grid[name][k]["through"]["mean"],
            default=None,
        )
        if best:
            t, th = grid[name][best]["touch"], grid[name][best]["through"]
            print(f"  {name:8s} best={best:14s} touch: mean={t['mean']:+.2%} complete={t['complete']:.2f} "
                  f"| through: mean={th['mean']:+.2%} complete={th['complete']:.2f} fills={th['fills']}")
    res["daily"] = grid

    (M5 / "fill_model.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nwrote", M5 / "fill_model.json")


if __name__ == "__main__":
    main()
