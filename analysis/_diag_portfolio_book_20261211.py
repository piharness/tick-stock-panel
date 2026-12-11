"""Portfolio-level book: one capital unit, sequential positions, real equity curve.

The walk-forward numbers above are per-trade IRRs and they assume unlimited capital
(one unit per trade, every day a new entry). A real account has one pot. This script runs
the book the way an account would run it: flat until an entry fires, then hold until every
leg is out, then flat again. That makes the return directly comparable to buy & hold.

Configs compared
  doc     : s=1.5%, gap=2%, 20d stop  (docs/structural-edge/etf-t-harvest.md)
  opt     : s=2.0%, gap=4%, 40d stop  (walk-forward winner, positive in both halves)
Entry: "time" = buy at the open (10:00 proxy); "bid" = resting bid at prev_close*(1-d).
Costs: commission 2bp round trip; "time" entry pays 1 tick of spread, "bid" does not.
Exit: resting ask; queue bracket (touch = filled, through = needs 1 tick past).
"""
from __future__ import annotations

import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "mm5" / "portfolio_book.json"
TICK, FEE = 0.001, 0.0002

ETFS = {"512400.SH": "有色", "515220.SH": "煤炭", "510300.SH": "沪深300",
        "159915.SZ": "创业板", "515450.SH": "红利低波", "588000.SH": "科创50"}

CONFIGS = {
    "doc": {"s": 0.015, "gap": 0.02, "stop": 20},
    "opt": {"s": 0.020, "gap": 0.04, "stop": 40},
}


def panel() -> pd.DataFrame:
    con = duckdb.connect()
    e = "read_parquet('data/kline_etf_enriched/date=*/part.parquet', union_by_name=True)"
    df = con.execute(
        f"select symbol,date,open,high,low,close from {e} where symbol in {tuple(ETFS)} order by symbol,date"
    ).df()
    df["date"] = pd.to_datetime(df["date"])
    return df


def run_book(g: pd.DataFrame, entry: str, d: float, s: float, gap: float, stop: int,
             queue: str = "touch") -> dict:
    """Cash + shares accounting. One capital unit, split into 3 equal tier budgets."""
    o, h, l, c = (g[k].values for k in ("open", "high", "low", "close"))
    n = len(g)
    buf = TICK if queue == "through" else 0.0
    tier_budget = 1.0 / 3.0
    cash, shares = 1.0, []          # shares: list of [qty, cost_px, entry_idx]
    equity = np.ones(n)
    trades = []
    for i in range(1, n):
        # --- entries
        if len(shares) == 0:
            if entry == "time":
                px = o[i]
                qty = tier_budget / px
                cash -= qty * px * (1 + TICK / px)   # cross the spread on entry
                shares.append([qty, px, i])
            else:
                level = round(c[i - 1] * (1 - d), 3)
                if l[i] <= level - buf:
                    qty = tier_budget / level
                    cash -= qty * level
                    shares.append([qty, level, i])
        else:
            if len(shares) < 3:
                nxt = shares[-1][1] * (1 - gap)
                if l[i] <= nxt - buf:
                    qty = min(tier_budget, cash) / nxt
                    cash -= qty * nxt
                    shares.append([qty, nxt, i])
        # --- exits
        still = []
        for qty, cp, idx in shares:
            if idx >= i:                      # T+1: shares bought today are frozen
                still.append([qty, cp, idx])
                continue
            if h[i] >= cp * (1 + s) + buf:
                cash += qty * cp * (1 + s) * (1 - FEE)
                trades.append({"exit": i, "days": i - idx, "pnl": s - FEE, "tiers": len(shares)})
            else:
                still.append([qty, cp, idx])
        shares = still
        # --- time stop on the oldest leg
        if shares and i - shares[0][2] >= stop:
            for qty, cp, idx in shares:
                cash += qty * c[i] * (1 - FEE)
                trades.append({"exit": i, "days": i - idx, "pnl": c[i] / cp - 1 - FEE,
                               "tiers": len(shares), "stopped": True})
            shares = []
        equity[i] = cash + sum(q * c[i] for q, _, _ in shares)
    eq = pd.Series(equity, index=g["date"].values)
    dd = float((eq / eq.cummax() - 1).min())
    t = pd.DataFrame(trades)
    return {
        "total": float(eq.iloc[-1] - 1),
        "ann": float(eq.iloc[-1] ** (250 / n) - 1) if eq.iloc[-1] > 0 else -1.0,
        "mdd": dd,
        "trades": int(len(t)),
        "p3": float((t["tiers"] >= 3).mean()) if len(t) else 0.0,
        "days_med": float(t["days"].median()) if len(t) else 0.0,
        "pnl_mean": float(t["pnl"].mean()) if len(t) else 0.0,
        "pnl_worst": float(t["pnl"].min()) if len(t) else 0.0,
        "time_in": float(np.mean([1.0 if eq < 0.9995 else 0.0 for eq in equity])),
        "bh": float(c[-1] / c[0] - 1),
    }


def main() -> None:
    p = panel()
    out = {}
    print(f"{'carrier':10s} {'cfg':5s} {'entry':5s} {'queue':8s} {'ann':>8s} {'mdd':>8s} {'trades':>7s} {'p3':>5s} {'days':>5s} {'time_in':>8s} {'buy&hold':>9s}")
    for sym, name in ETFS.items():
        g = p[p.symbol == sym].reset_index(drop=True)
        if len(g) < 120:
            continue
        out[name] = {}
        for cname, cfg in CONFIGS.items():
            for entry in ("time", "bid"):
                for queue in ("touch", "through"):
                    r = run_book(g, entry, 0.005, cfg["s"], cfg["gap"], cfg["stop"], queue)
                    out[name][f"{cname}_{entry}_{queue}"] = r
                    if queue == "through":
                        print(f"{name:10s} {cname:5s} {entry:5s} {queue:8s} {r['ann']:+8.1%} {r['mdd']:+8.1%} "
                              f"{r['trades']:7d} {r['p3']:5.2f} {r['days_med']:5.0f} {r['time_in']:8.0%} {r['bh']:+9.1%}")
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nwrote", OUT)


if __name__ == "__main__":
    main()
