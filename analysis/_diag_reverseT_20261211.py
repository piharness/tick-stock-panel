"""Reverse-T mechanics: after you sell a bounce, do you get it back or do you get left behind?

User's claim: "即使被套也能做倒T解套" - sell the base into a bounce, rebuy lower, repeat,
each cycle cuts the cost basis. That only works if price comes back after you sell.
So measure, conditional on a +s bounce from a local low:
  success  = price returns to the sell level (or below) within N days -> rebuy, cost cut
  run-away = price goes +3% above the sell level first -> you sold the base into a rally
  neither  = still above the sell level at day N
"""
from __future__ import annotations
import json
from pathlib import Path
import duckdb, numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "analog" / "reverseT_20261211.json"

def study(close: np.ndarray, s: float, N: int = 10) -> dict:
    n = len(close)
    ok = ret = run = none = 0
    for t in range(10, n - N):
        low10 = close[t - 10 : t].min()
        if close[t] < low10 * (1 + s):
            continue
        sell = close[t]
        res = "none"
        for j in range(t + 1, t + N + 1):
            if close[j] <= sell * (1 - 0.001):
                res = "ok"; break
            if close[j] >= sell * (1 + 0.03):
                res = "run"; break
        ok += res == "ok"; run += res == "run"; none += res == "none"
    tot = ok + run + none
    return {"n": tot, "ok": ok / tot if tot else None, "run": run / tot if tot else None,
            "none": none / tot if tot else None}

def main():
    con = duckdb.connect()
    e = "read_parquet('data/kline_etf_enriched/date=*/part.parquet', union_by_name=true)"
    names = {"512400.SH":"有色","515220.SH":"煤炭","510300.SH":"沪深300","159915.SZ":"创业板",
             "588000.SH":"科创50","515450.SH":"红利低波"}
    etf = con.execute(f"select symbol,date,close from {e} where symbol in {tuple(names)} order by symbol,date").df()
    etf["date"] = pd.to_datetime(etf["date"])
    out = {"etf": {}, "index": {}}
    print("== reverse-T on real ETFs, 13 months (sell on a +s bounce from 10d low) ==")
    print(f"{'carrier':10s} " + " ".join(f"{'s='+format(s,'.1%'):>22s}" for s in (0.010, 0.015, 0.020)))
    print(f"{'':10s} " + " ".join(f"{'ok / run / none':>22s}" for _ in range(3)))
    for sym, name in names.items():
        g = etf[etf.symbol == sym].reset_index(drop=True)
        if len(g) < 60: continue
        c = g["close"].values
        row = {}
        cells = []
        for s in (0.010, 0.015, 0.020):
            r = study(c, s, 10)
            row[f"{s:.3f}"] = r
            cells.append(f"{r['ok']:.0%} / {r['run']:.0%} / {r['none']:.0%}")
        out["etf"][name] = row
        print(f"{name:10s} " + " ".join(f"{c:>22s}" for c in cells))

    print("\n== same, long index history ==")
    for sym, name in {"000300.SH":"沪深300","000819.SH":"有色","399998.SZ":"煤炭","399006.SZ":"创业板"}.items():
        p = pd.read_parquet(IDX / f"{sym}.parquet").sort_values("date")
        c = p["close"].values
        row = {}
        for s in (0.010, 0.015, 0.020):
            row[f"{s:.3f}"] = study(c, s, 10)
        out["index"][name] = row
        r15 = row["0.015"]
        print(f"{name:8s} s=1.5%: ok={r15['ok']:.0%} run={r15['run']:.0%} none={r15['none']:.0%} (n={r15['n']})")

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nwrote", OUT)

if __name__ == "__main__":
    main()

# ---------------------------------------------------------------- P&L of one reverse-T
def revt_pnl(close: np.ndarray, s: float, N: int = 10) -> dict:
    """Sell a +s bounce, cover at first touch of the sell price or at day N."""
    n = len(close); out = []
    for t in range(10, n - N):
        low10 = close[t - 10 : t].min()
        if close[t] < low10 * (1 + s):
            continue
        sell = close[t]; cover = close[t + N]
        for j in range(t + 1, t + N + 1):
            if close[j] <= sell * (1 - 0.001):
                cover = close[j]; break
        out.append(sell / cover - 1)   # short: gain when cover < sell
    a = np.array(out)
    return {"n": len(a), "mean": float(a.mean()), "median": float(np.median(a)),
            "win": float((a > 0).mean()), "p10": float(np.percentile(a, 10)), "worst": float(a.min())}

if __name__ == "__main__":
    print("\n== one reverse-T: sell a +s bounce, cover on return (or at day N) ==")
    con = duckdb.connect()
    e = "read_parquet('data/kline_etf_enriched/date=*/part.parquet', union_by_name=true)"
    for sym, name in {"512400.SH":"有色","515220.SH":"煤炭","510300.SH":"沪深300",
                      "159915.SZ":"创业板","515450.SH":"红利低波"}.items():
        g = con.execute(f"select date,close from {e} where symbol='{sym}' order by date").df()
        c = pd.to_numeric(g["close"], errors="coerce").dropna().values
        line = []
        for s in (0.010, 0.015, 0.020):
            for N in (5, 10):
                r = revt_pnl(c, s, N)
                line.append(f"s{s:.1%}/N{N}: {r['mean']:+.2%} win{r['win']:.0%} n={r['n']}")
        print(f"{name:8s} " + " | ".join(line))
