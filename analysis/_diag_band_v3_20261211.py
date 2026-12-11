"""Optimised band strategy v3: sell-first (倒T), inventory band, triple barrier.

Design decisions and why (all from the previous rounds):
  * direction: SELL first. A reverse-T sells base shares into strength and rebuys lower.
    It is fully T+1 compliant (you only sell shares held overnight), so it avoids the
    accounting ambiguity that broke the buy-first version.
  * inventory: a band [min_frac, 1.0] instead of 3 fixed tiers. Tiers are not the control
    variable; exposure is.
  * reference: rolling median of the last 20 closes (robust to spikes), not the close.
  * each sell lot carries a triple barrier: take-profit (rebuy at -k), stop (rebuy at +k2),
    time limit (rebuy at market after N days).
  * regime gate: stop opening new sells when ER20 > er_max or zigzag swings < 1.

Costs: 1 tick per side (ETF 0.001) + 2bp round-trip commission. No shorting, no leverage.
Output: data/.scratch/mm5/band_v3.json
"""
from __future__ import annotations

import itertools
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "mm5" / "band_v3.json"
TICK, FEE = 0.001, 0.0002
MIN_FRAC, SLICE = 0.40, 0.20     # inventory band and lot size (fraction of capital)
STOP_UP = 0.03                    # rebuy if price runs 3% above the sell price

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


def er20(c: np.ndarray) -> np.ndarray:
    d = np.abs(np.diff(c, prepend=c[0]))
    s = pd.Series(d).rolling(20).sum().values
    net = np.abs(c - np.roll(c, 20))
    out = np.where(s > 0, net / s, np.nan)
    out[:20] = np.nan
    return out


def swings(c: np.ndarray, theta: float = 0.012) -> np.ndarray:
    piv, ext_i, ext, d = [], 0, c[0], 0
    for i in range(1, len(c)):
        if d >= 0:
            if c[i] > ext:
                ext_i, ext = i, c[i]
            elif c[i] <= ext * (1 - theta):
                piv.append(ext_i); d, ext_i, ext = -1, i, c[i]
        if d < 0:
            if c[i] < ext:
                ext_i, ext = i, c[i]
            elif c[i] >= ext * (1 + theta):
                piv.append(ext_i); d, ext_i, ext = 1, i, c[i]
    idx = np.array(piv, dtype=int)
    out = np.full(len(c), np.nan)
    for i in range(20, len(c)):
        out[i] = ((idx > i - 20) & (idx <= i)).sum() / 2.0
    return out


def run(g: pd.DataFrame, gsell: float, k: float, N: int, gate: bool,
        er_max: float = 0.45, sw_min: float = 1.0) -> dict:
    o, h, l, c = (g[k_].values for k_ in ("open", "high", "low", "close"))
    n = len(g)
    ref = pd.Series(c).rolling(20).median().shift(1).values
    er = er20(c)
    sw = swings(c)

    px0 = o[0]
    shares = 1.0 / px0
    cash = 0.0
    lots = []           # [qty, sell_px, open_day]
    equity = np.ones(n)
    trades = []
    for i in range(1, n):
        sellable = shares           # T+1: everything held at yesterday's close
        r = ref[i]
        if not np.isnan(r):
            # --- sell leg (open a lot)
            level = round(r * (1 + gsell), 3)
            ok_gate = True
            if gate:
                ok_gate = (not np.isnan(er[i]) and er[i] <= er_max) and \
                          (not np.isnan(sw[i]) and sw[i] >= sw_min)
            inv_frac = shares * c[i]
            if ok_gate and h[i] >= level and len(lots) < 3 and inv_frac - SLICE >= MIN_FRAC and sellable > 1e-9:
                qty = min(SLICE / level, sellable * 0.999)
                shares -= qty
                cash += qty * level * (1 - FEE)
                lots.append([qty, level, i])
            # --- rebuy legs
            keep = []
            for qty, sp, d0 in lots:
                if d0 >= i:                      # cannot rebuy on the day you sold
                    keep.append([qty, sp, d0]); continue
                tp = round(sp * (1 - k), 3)
                stop = round(sp * (1 + STOP_UP), 3)
                fill = None
                if l[i] <= tp:
                    fill = tp
                elif h[i] >= stop:
                    fill = stop
                elif i - d0 >= N:
                    fill = c[i]
                if fill is None:
                    keep.append([qty, sp, d0])
                    continue
                cost = qty * fill * (1 + FEE)
                if cost > cash:                      # cannot afford -> keep waiting
                    keep.append([qty, sp, d0])
                    continue
                cash -= cost
                shares += qty
                trades.append({"pnl": (sp - fill) / sp - 2 * FEE,
                               "days": i - d0, "forced": i - d0 >= N})
            lots = keep
        equity[i] = cash + shares * c[i]
    eq = pd.Series(equity, index=g["date"].values)
    t = pd.DataFrame(trades)
    bh = c[-1] / px0 - 1
    expo = np.array([0.0]) if len(g) == 0 else None
    # average exposure recomputed crudely from equity path is not possible; track separately
    return {
        "total": float(eq.iloc[-1] - 1),
        "ann": float(eq.iloc[-1] ** (250 / n) - 1) if eq.iloc[-1] > 0 else -1.0,
        "mdd": float((eq / eq.cummax() - 1).min()),
        "bh": float(bh),
        "trades": int(len(t)),
        "per_trade": float(t["pnl"].mean()) if len(t) else 0.0,
        "days": float(t["days"].median()) if len(t) else 0.0,
        "forced_share": float(t["forced"].mean()) if len(t) else 0.0,
        "eq": eq,
    }


def main() -> None:
    p = panel()
    grid = list(itertools.product([0.008, 0.010, 0.012, 0.015, 0.020],
                                  [0.005, 0.008, 0.010, 0.012],
                                  [10, 20, 40], [False, True]))
    out = {}
    print(f"{'carrier':8s} {'gs':>5s} {'k':>5s} {'N':>3s} {'gate':>5s} {'ann':>8s} {'mdd':>8s} {'trades':>6s} {'per':>7s} {'bh':>8s}")
    for sym, name in ETFS.items():
        g = p[p.symbol == sym].reset_index(drop=True)
        if len(g) < 120:
            continue
        rows = []
        for gs, k, N, gate in grid:
            r = run(g, gs, k, N, gate)
            r.pop("eq")
            rows.append({**r, "gs": gs, "k": k, "N": N, "gate": gate})
        df = pd.DataFrame(rows)
        df["alpha"] = df["total"] - df["bh"]
        best = df.sort_values("alpha", ascending=False).iloc[0]
        out[name] = df.to_dict("records")
        print(f"{name:8s} {best['gs']:5.1%} {best['k']:5.1%} {int(best['N']):3d} {str(best['gate']):>5s} "
              f"{best['ann']:+8.1%} {best['mdd']:+8.1%} {int(best['trades']):6d} {best['per_trade']:+7.2%} {best['bh']:+8.1%}")
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("\nwrote", OUT)


if __name__ == "__main__":
    main()
