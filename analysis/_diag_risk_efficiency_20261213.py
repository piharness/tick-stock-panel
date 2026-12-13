"""Two questions from the user's challenge:

1. Is a 20% broad-base book actually worse than 60% dividend + 40% treasury?
   -> compare realised risk/return of several allocations over the same 270 sessions.

2. Under the SAME risk, does the clearance combo earn extra return?
   -> cross-sectional excess return (ret_rel) by S x D bucket, clustered by date.

Read-only.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import polars as pl

KLINE = "data/kline_etf_enriched/date=*/part.parquet"
SYMS = {
    "510050.SH": "50ETF",
    "510500.SH": "500ETF",
    "512100.SH": "1000ETF",
    "512890.SH": "红利低波",
    "511100.SH": "基准国债",
    "159915.SZ": "创业板",
    "588000.SH": "科创50",
}


def load_returns() -> pl.DataFrame:
    px = (
        pl.scan_parquet(KLINE, hive_partitioning=False)
        .select(["symbol", "date", "change_pct"])
        .filter(pl.col("symbol").is_in(list(SYMS)) & pl.col("change_pct").is_not_null())
        .collect(streaming=True)
    )
    w = px.pivot(index="date", on="symbol", values="change_pct", aggregate_function="last").sort("date")
    return w.drop_nulls()


def metrics(nav: np.ndarray) -> dict:
    r = nav[1:] / nav[:-1] - 1
    n = len(nav) - 1
    total = nav[-1] / nav[0] - 1
    vol = r.std(ddof=1) * np.sqrt(252)
    dd = (nav / np.maximum.accumulate(nav) - 1).min()
    ann = (1 + total) ** (252 / n) - 1
    dn = r[r < 0]
    sortino = (r.mean() / dn.std(ddof=1) * np.sqrt(252)) if len(dn) > 5 and dn.std() > 0 else np.nan
    return dict(total=total, ann=ann, vol=vol, mdd=dd, calmar=(ann / abs(dd) if dd < 0 else np.nan), sortino=sortino)


def part1(w: pl.DataFrame) -> None:
    print("=" * 100)
    print(f"PART 1  realised performance {w['date'].min()} .. {w['date'].max()} ({w.height} sessions)")
    print("=" * 100)
    R = {s: w[s].to_numpy() for s in w.columns if s != "date"}

    def port(weights: dict[str, float]) -> np.ndarray:
        r = np.zeros(w.height)
        for s, wt in weights.items():
            r += wt * R[s]
        return np.concatenate([[1.0], np.cumprod(1 + r)])

    books = {
        "A 20% 三宽基+80%现金": {"510050.SH": 0.067, "510500.SH": 0.067, "512100.SH": 0.066},
        "B 60%红利+40%国债": {"512890.SH": 0.60, "511100.SH": 0.40},
        "C 100%红利低波": {"512890.SH": 1.0},
        "D 100%三宽基": {"510050.SH": 0.34, "510500.SH": 0.33, "512100.SH": 0.33},
        "E 50%创业板+50%国债": {"159915.SZ": 0.50, "511100.SH": 0.50},
        "F 65%三宽基+35%国债": {"510050.SH": 0.22, "510500.SH": 0.22, "512100.SH": 0.21, "511100.SH": 0.35},
        "G 50%科创50+50%国债": {"588000.SH": 0.50, "511100.SH": 0.50},
        "H 60红利+25国债+15三宽基": {"512890.SH": 0.60, "511100.SH": 0.25, "510050.SH": 0.05, "510500.SH": 0.05, "512100.SH": 0.05},
        "I 45红利+30国债+25三宽基": {"512890.SH": 0.45, "511100.SH": 0.30, "510050.SH": 0.084, "510500.SH": 0.083, "512100.SH": 0.083},
        "J 70红利+30国债": {"512890.SH": 0.70, "511100.SH": 0.30},
    }
    print(f"{'book':<24}{'total':>9}{'ann':>9}{'vol':>8}{'maxDD':>9}{'Calmar':>8}{'Sortino':>9}")
    for name, wt in books.items():
        m = metrics(port(wt))
        print(
            f"{name:<24}{m['total']:>9.1%}{m['ann']:>9.1%}{m['vol']:>8.1%}"
            f"{m['mdd']:>9.1%}{m['calmar']:>8.2f}{m['sortino']:>9.2f}"
        )
    print("\n  A 的 80% 现金按 0% 计（实际货基约 1.5%，会再抬 1.2pp）")


def part2() -> None:
    spec = importlib.util.spec_from_file_location("ec", "analysis/_diag_etf_clearance_tail.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    df = m.load()
    df = m.qcut(df, "S", 5, "S5")
    df = df.filter(pl.col("D").is_not_null() & (pl.col("D").abs() <= 0.5))
    df = m.qcut(df, "D", 5, "D5")

    # risk-adjusted alpha: regress fwd_ret20 on vol20 + r60 within each date, take residual
    out = []
    for d, g in df.group_by("date", maintain_order=True):
        g = g.drop_nulls(["vol20", "r60", "fwd_ret20", "fwd_dd_rel"])
        if g.height < 100:
            continue
        X = np.column_stack([np.ones(g.height), g["vol20"].to_numpy(), g["r60"].to_numpy()])
        y = g["fwd_ret20"].to_numpy()
        beta, *_ = np.linalg.lstsq(X, y, rcond=None)
        alpha = y - X @ beta
        out.append(g.select(["date", "S5", "D5", "fwd_dd_rel", "fwd_ret20"]).with_columns(pl.Series("alpha", alpha)))
    a = pl.concat(out)

    print("\n" + "=" * 100)
    print("PART 2  20d alpha net of vol20 & r60 (cross-sectional, date-clustered)")
    print("=" * 100)
    print(f"{'S5(0=dry)':<10}{'n':>7}{'alpha_bp':>10}{'t':>7}{'P(dd_rel<=-10%)':>18}{'beta_ret20':>12}")
    for s in sorted(a["S5"].unique().to_list()):
        g = a.filter(pl.col("S5") == s)
        al = g["alpha"].to_numpy()
        # cluster by date
        dd = g.group_by("date").agg(pl.col("alpha").mean().alias("m")).sort("date")
        v = dd["m"].to_numpy()
        t = v.mean() / (v.std(ddof=1) / np.sqrt(len(v))) if len(v) > 2 else np.nan
        print(
            f"S={s:<8}{g.height:>7}{al.mean()*1e4:>10.1f}{t:>7.2f}"
            f"{(g['fwd_dd_rel'] <= -0.10).mean():>18.1%}{g['fwd_ret20'].mean():>12.1%}"
        )

    print(f"\n  {'S5 x D5 cell (alpha bp, n>=300)':<34}{'alpha_bp':>10}{'P(dd_rel<=-10)':>16}")
    cells = (
        a.group_by(["S5", "D5"])
        .agg(pl.len().alias("n"), pl.col("alpha").mean().alias("al"), (pl.col("fwd_dd_rel") <= -0.10).mean().alias("p"))
        .filter(pl.col("n") >= 300)
        .sort("al", descending=True)
    )
    for r in cells.head(8).iter_rows(named=True):
        print(f"  S={r['S5']} D={r['D5']:<26}{r['al']*1e4:>10.1f}{r['p']:>16.1%}")
    print("  --- worst ---")
    for r in cells.tail(4).iter_rows(named=True):
        print(f"  S={r['S5']} D={r['D5']:<26}{r['al']*1e4:>10.1f}{r['p']:>16.1%}")


if __name__ == "__main__":
    w = load_returns()
    part1(w)
    part2()
