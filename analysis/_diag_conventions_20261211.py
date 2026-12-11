"""Two accounting conventions for the same rule - and why the sign flips.

Convention A ("tier-only inventory"): each tier bought today becomes sellable tomorrow.
    The 25% base is untouched. Same-day round trips are impossible.

Convention B ("base as sellable collateral"): T+1 limits *sales* to yesterday's holding,
    not to the specific lot. With a 25% base always held, one 25% sale per day is legal,
    so a tier bought at 10:00 can be matched against a base share sold at 14:00.
    Economically that is selling the base and holding the frozen new lot - the base's cost
    basis rotates down, but the *exposure* is unchanged. The +s is a realised
    mark-to-market gain on the base, not a spread earned from a counterparty.

That distinction is the whole ballgame: the two conventions differ by tens of percentage
points a year on identical price paths. Any P&L claim that does not name its convention
is not a P&L claim.

Output: data/.scratch/mm5/conventions.json
"""
from __future__ import annotations

import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "mm5" / "conventions.json"
TICK, FEE, BASE = 0.001, 0.0002, 0.25

ETFS = {"512400.SH": "有色", "515220.SH": "煤炭", "510300.SH": "沪深300",
        "159915.SZ": "创业板", "515450.SH": "红利低波", "588000.SH": "科创50"}
CONFIGS = {"doc": {"s": 0.015, "gap": 0.02, "stop": 20}, "opt": {"s": 0.020, "gap": 0.04, "stop": 40}}


def panel() -> pd.DataFrame:
    con = duckdb.connect()
    e = "read_parquet('data/kline_etf_enriched/date=*/part.parquet', union_by_name=True)"
    df = con.execute(
        f"select symbol,date,open,high,low,close from {e} where symbol in {tuple(ETFS)} order by symbol,date"
    ).df()
    df["date"] = pd.to_datetime(df["date"])
    return df


def book(g: pd.DataFrame, s: float, gap: float, stop: int, convention: str,
         entry: str = "time", d_entry: float = 0.005) -> dict:
    o, h, l, c = (g[k].values for k in ("open", "high", "low", "close"))
    n = len(g)
    px0 = o[0]
    base_qty = BASE / px0
    cash = 1.0 - BASE
    legs = []                     # [qty, cost_px, entry_idx]
    equity = np.ones(n)
    exp_series = []
    trades = []
    for i in range(1, n):
        sellable = base_qty + sum(lg[0] for lg in legs)   # T+1: yesterday's holding
        # ---- entry (one new tier per day at most)
        if len(legs) < 3 and cash >= BASE * 0.99:
            if entry == "time":
                px = o[i]
            else:
                px = round(c[i - 1] * (1 - d_entry), 3)
                px = px if l[i] <= px - TICK else None
            if px:
                qty = min(BASE, cash) / (px * (1 + (TICK / px if entry == "time" else 0.0)))
                cost = qty * px * (1 + (TICK / px if entry == "time" else 0.0))
                if cost <= cash:
                    cash -= cost
                    legs.append([qty, px, i])
        # ---- exits
        keep = []
        for qty, cp, idx in legs:
            eligible = (convention == "B") or (idx < i)
            if eligible and sellable > 1e-9 and h[i] >= cp * (1 + s) + TICK:
                q = min(qty, sellable)
                cash += q * cp * (1 + s) * (1 - FEE)
                sellable -= q
                trades.append({"exit": i, "days": i - idx, "pnl": s - FEE})
                qty -= q
            if qty > 1e-9:
                keep.append([qty, cp, idx])
        legs = keep
        # ---- time stop (sell, do not delete)
        expired = [lg for lg in legs if i - lg[2] >= stop]
        if expired:
            for qty, cp, idx in expired:
                cash += qty * c[i] * (1 - FEE)
                trades.append({"exit": i, "days": i - idx, "pnl": c[i] / cp - 1 - FEE})
            legs = [lg for lg in legs if i - lg[2] < stop]
        equity[i] = cash + (base_qty + sum(lg[0] for lg in legs)) * c[i]
        exp_series.append((base_qty + sum(lg[0] for lg in legs)) * c[i] / equity[i])
    eq = pd.Series(equity, index=g["date"].values)
    expo = np.array(exp_series)
    t = pd.DataFrame(trades)
    return {
        "total": float(eq.iloc[-1] - 1),
        "ann": float(eq.iloc[-1] ** (250 / n) - 1) if eq.iloc[-1] > 0 else -1.0,
        "mdd": float((eq / eq.cummax() - 1).min()),
        "trades": int(len(t)),
        "pnl_mean": float(t["pnl"].mean()) if len(t) else 0.0,
        "days_med": float(t["days"].median()) if len(t) else 0.0,
        "exposure": float(np.mean(expo)) if len(expo) else 1.0,
        "exposure_end": float(expo[-1]) if len(expo) else 1.0,
        "alpha_vs_beta": float((eq.iloc[-1] - 1) - (np.mean(expo) if len(expo) else 1.0) * (c[-1] / c[0] - 1)),
        "bh": float(c[-1] / c[0] - 1),
        "bh_ann": float((c[-1] / c[0]) ** (250 / n) - 1),
    }


def main() -> None:
    p = panel()
    out = {}
    print(f"{'carrier':10s} {'cfg':4s} {'conv':5s} {'entry':5s} {'total':>8s} {'ann':>8s} {'mdd':>8s} {'expo':>6s} {'alpha':>8s} {'trades':>7s} {'buy&hold':>9s}")
    for sym, name in ETFS.items():
        g = p[p.symbol == sym].reset_index(drop=True)
        if len(g) < 120:
            continue
        out[name] = {}
        for cname, cfg in CONFIGS.items():
            for conv in ("A", "B"):
                for entry in ("time", "bid"):
                    r = book(g, cfg["s"], cfg["gap"], cfg["stop"], conv, entry)
                    out[name][f"{cname}_{conv}_{entry}"] = r
                    print(f"{name:10s} {cname:4s} {conv:5s} {entry:5s} {r['total']:+8.1%} {r['ann']:+8.1%} {r['mdd']:+8.1%} "
                          f"{r['exposure']:6.0%} {r['alpha_vs_beta']:+8.1%} {r['trades']:7d} {r['bh']:+9.1%}")
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nwrote", OUT)


if __name__ == "__main__":
    main()
