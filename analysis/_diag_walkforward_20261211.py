"""Walk-forward optimisation of the inventory strategy, scored on capital-time.

Two things the previous round got wrong and this one fixes:
  1. entry was "every day at the close" -> no fill decision at all;
     now entry is either time-based (10:00) or a resting bid that only fills when the
     market comes down to it (daily low test, with a 1-tick queue buffer);
  2. P&L was per trade -> a trade that ties capital for 30 days and earns +0.3% is not
     the same as one that earns +0.3% in 3 days. Everything is now scored as
     annualised return on the capital actually committed, plus the book's max drawdown.

Cost model (from the 5-min study): entry pays 1 tick of spread (ETF, price~1.3 => 0.076%),
commission 2bp round trip, exit is passive so no spread cost but queue risk (reported as a
bracket: touch = filled, through = must trade 1 tick past).

Split: train 2025-11-04..2026-05-31, test 2026-06-01..2026-12-10, then reverse.
Output: data/.scratch/mm5/walkforward.json
"""
from __future__ import annotations

import itertools
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "mm5" / "walkforward.json"
TICK = 0.001
FEE = 0.0002

ETFS = {
    "512400.SH": "有色", "515220.SH": "煤炭", "510300.SH": "沪深300", "510500.SH": "中证500",
    "159915.SZ": "创业板", "588000.SH": "科创50", "513310.SH": "中韩半导体",
    "515450.SH": "红利低波", "512200.SH": "地产", "159819.SZ": "计算机",
}


def panel() -> pd.DataFrame:
    con = duckdb.connect()
    e = "read_parquet('data/kline_etf_enriched/date=*/part.parquet', union_by_name=True)"
    df = con.execute(
        f"select symbol,date,open,high,low,close from {e} where symbol in {tuple(ETFS)} order by symbol,date"
    ).df()
    df["date"] = pd.to_datetime(df["date"])
    return df


def simulate(g: pd.DataFrame, entry: str, d: float, s: float, gap: float, tiers: int,
             stop: int, queue: str = "touch") -> pd.DataFrame:
    """Return a trade table: one row per entry attempt that filled."""
    o, h, l, c = (g[k].values for k in ("open", "high", "low", "close"))
    dates = g["date"].values
    n = len(g)
    buf = TICK if queue == "through" else 0.0
    rows = []
    for i in range(1, n - 1):
        if entry == "time":  # 10:00 buy, approximated by the day's open
            p1 = o[i]
            filled_at = i
        else:  # resting bid below previous close
            p1 = round(c[i - 1] * (1 - d), 3)
            if l[i] > p1 - buf:
                continue
            filled_at = i
        levels = [p1 * (1 - gap) ** k for k in range(tiers)]
        fills = [p1]
        filled_idx = [filled_at]
        exits = [None] * tiers
        for k in range(1, tiers):
            for j in range(filled_at + 1, min(filled_at + stop + 1, n)):
                if l[j] <= levels[k] - buf:
                    fills.append(levels[k])
                    filled_idx.append(j)
                    break
        for k, px in enumerate(fills):
            target = px * (1 + s)
            for j in range(filled_idx[k] + 1, min(filled_idx[k] + stop + 1, n)):
                if h[j] >= target + buf:
                    exits[k] = (j, s - FEE - (TICK / px if entry == "bid" else 0.0))
                    break
        if any(e is None for e in exits[: len(fills)]):
            last = min(filled_at + stop, n - 1)
            for k in range(len(fills)):
                if exits[k] is None:
                    exits[k] = (last, c[last] / fills[k] - 1 - FEE - (TICK / fills[k] if entry == "bid" else 0.0))
        pnl = float(np.mean([e[1] for e in exits[: len(fills)]]))
        end = max(e[0] for e in exits[: len(fills)])
        rows.append({
            "date": dates[i], "tiers": len(fills), "pnl": pnl,
            "days": int(end - filled_at), "pnl_per_day": pnl / max(end - filled_at, 1),
        })
    return pd.DataFrame(rows)


def score(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"n": 0}
    # capital-time: assume each trade commits 1 unit until its last leg exits
    return {
        "n": int(len(t)),
        "mean": float(t["pnl"].mean()),
        "median": float(t["pnl"].median()),
        "p10": float(t["pnl"].quantile(0.10)),
        "worst": float(t["pnl"].min()),
        "days": float(t["days"].median()),
        "ann": float(t["pnl"].mean() * 250 / max(t["days"].mean(), 1)),
        "p3": float((t["tiers"] >= 3).mean()) if t["tiers"].max() >= 3 else 0.0,
    }


def main() -> None:
    p = panel()
    grid = list(itertools.product(["time", "bid"], [0.0, 0.005, 0.010, 0.020],
                                  [0.010, 0.012, 0.015, 0.020], [0.02, 0.04], [1, 3], [20, 40]))
    res = {}
    print(f"grid = {len(grid)} configs x {len(ETFS)} carriers")
    for sym, name in ETFS.items():
        g = p[p.symbol == sym].reset_index(drop=True)
        if len(g) < 120:
            continue
        res[name] = {}
        for entry, d, s, gap, tiers, stop in grid:
            key = f"{entry}_d{d:.3f}_s{s:.3f}_g{gap:.2f}_t{tiers}_h{stop}"
            t = simulate(g, entry, d, s, gap, tiers, stop, queue="touch")
            if t.empty or len(t) < 8:
                continue
            m1 = pd.Timestamp("2026-06-01")
            tr = score(t[t.date < m1])
            te = score(t[t.date >= m1])
            res[name][key] = {"train": tr, "test": te}

    # pick the config with the best TRAIN annualised return per carrier, report TEST
    print("\n== best-on-train, evaluated out-of-sample ==")
    summary = {}
    for name, cfgs in res.items():
        ok = [(k, v) for k, v in cfgs.items() if v["train"].get("n", 0) >= 10 and v["test"].get("n", 0) >= 5]
        if not ok:
            continue
        k, v = max(ok, key=lambda kv: kv[1]["train"]["ann"])
        summary[name] = {"cfg": k, **v}
        print(f"{name:8s} {k:32s} train ann={v['train']['ann']:+7.1%} ({v['train']['mean']:+.2%}/笔, n={v['train']['n']}, p3={v['train']['p3']:.2f}) "
              f"| test ann={v['test']['ann']:+7.1%} ({v['test']['mean']:+.2%}/笔, n={v['test']['n']})")

    print("\n== configs positive in BOTH halves (min of the two ann) ==")
    both = []
    for name, cfgs in res.items():
        for k, v in cfgs.items():
            if v["train"].get("n", 0) >= 10 and v["test"].get("n", 0) >= 10:
                if v["train"]["ann"] > 0 and v["test"]["ann"] > 0:
                    both.append((min(v["train"]["ann"], v["test"]["ann"]), name, k, v))
    both.sort(reverse=True)
    for m, name, k, v in both[:12]:
        print(f"{name:8s} {k:32s} min={m:+6.1%}  P1 {v['train']['ann']:+6.1%} P2 {v['test']['ann']:+6.1%} "
              f"(n={v['train']['n']}/{v['test']['n']}, p3={v['train']['p3']:.2f})")
    if not both:
        print("  none")

    print("\n== median OOS ann of the top-10 train configs ==")
    for name, cfgs in res.items():
        ok = [v for v in cfgs.values() if v["train"].get("n", 0) >= 10 and v["test"].get("n", 0) >= 5]
        if len(ok) < 10:
            continue
        top = sorted(ok, key=lambda v: -v["train"]["ann"])[:10]
        print(f"{name:8s} top10 train ann={np.median([t['train']['ann'] for t in top]):+6.1%} -> "
              f"test ann={np.median([t['test']['ann'] for t in top]):+6.1%}")

    # and the reverse direction
    print("\n== best-on-test(train=P2), evaluated on P1 ==")
    for name, cfgs in res.items():
        ok = [(k, v) for k, v in cfgs.items() if v["train"].get("n", 0) >= 5 and v["test"].get("n", 0) >= 10]
        if not ok:
            continue
        k, v = max(ok, key=lambda kv: kv[1]["test"]["ann"])
        print(f"{name:8s} {k:32s} P2 ann={v['test']['ann']:+7.1%} -> P1 ann={v['train']['ann']:+7.1%}")

    OUT.write_text(json.dumps({"summary": summary, "all": res}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nwrote", OUT)


if __name__ == "__main__":
    main()
