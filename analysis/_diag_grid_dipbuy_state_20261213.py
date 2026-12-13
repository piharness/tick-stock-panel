"""Narrow-caliber retest: the -2% buy / +1.5% sell grid restricted to ETFs that
were ACTUALLY in bottom_forming on that date (causal replay), and split by theme.

The previous run pooled every ETF-day, which mixes regimes. This one keeps only
the state the user is talking about.

Read-only.
"""
from __future__ import annotations

import importlib.util
import json

import numpy as np
import polars as pl

STATE = "data/.scratch/etf_state_history.parquet"
LATEST = "data/etf_lifecycle/latest.json"


def load_events() -> pl.DataFrame:
    spec = importlib.util.spec_from_file_location("gd", "analysis/_diag_grid_dipbuy_20261213.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    ev = m.build()
    st = pl.read_parquet(STATE).with_columns(pl.col("date").str.to_date("%Y-%m-%d"))
    return ev.join(st, on=["symbol", "date"], how="left")


def meta_map() -> pl.DataFrame:
    j = json.load(open(LATEST, encoding="utf-8"))
    rows = [{"symbol": x["symbol"], "theme": x.get("theme"), "category": x.get("category")} for x in j["items"]]
    return pl.DataFrame(rows).unique("symbol")


def report(ev: pl.DataFrame, label: str) -> None:
    if ev.height < 30:
        print(f"{label:<40}{ev.height:>7}  (too few)")
        return
    win = ev["win"].mean()
    lose_close = float(ev.filter(~pl.col("win"))["to_close"].mean())
    e = win * 0.015 + (1 - win) * lose_close
    print(
        f"{label:<40}{ev.height:>7}{win:>8.1%}{e:>9.2%}{e-0.0009:>10.2%}"
        f"{ev['mae'].median():>9.1%}{ev['mae'].quantile(0.10):>9.1%}"
    )


def main() -> None:
    ev = load_events()
    ev = ev.with_columns(pl.col("state").fill_null("unknown"))
    print(f"events with a known state: {ev.height:,} / dates {ev['date'].n_unique()}")

    hdr = f"{'bucket':<40}{'n':>7}{'hit':>8}{'E_raw':>9}{'E_cost':>10}{'MAE_med':>9}{'MAE_p10':>9}"
    print("\n" + "=" * 95)
    print("A. SAME RULE, SPLIT BY THE ETF'S ACTUAL STATE (causal replay)")
    print("=" * 95)
    print(hdr)
    print("-" * 95)
    for s in ["bottom_forming", "downtrend", "uptrend", "top_forming", "range"]:
        report(ev.filter(pl.col("state") == s), f"state = {s}")

    bf = ev.filter(pl.col("state") == "bottom_forming")
    print("\n" + "=" * 95)
    print(f"B. WITHIN bottom_forming ({bf.height} events): by how deep the day fell")
    print("=" * 95)
    print(hdr)
    print("-" * 95)
    for lo, hi, name in [
        (-0.03, -0.02, "dip -2.0~-3%"),
        (-0.04, -0.03, "dip -3~-4%"),
        (-0.06, -0.04, "dip -4~-6%"),
        (-0.20, -0.06, "dip < -6%"),
    ]:
        s = bf.filter((pl.col("worst_dn") >= lo) & (pl.col("worst_dn") < hi))
        report(s, name)

    print("\n" + "=" * 95)
    print("C. WITHIN bottom_forming: by theme (>=60 events)")
    print("=" * 95)
    mm = meta_map()
    bf2 = bf.join(mm, on="symbol", how="left")
    g = (
        bf2.group_by("theme")
        .agg(
            pl.len().alias("n"),
            pl.col("win").mean().alias("hit"),
            pl.col("mae").median().alias("mae"),
        )
        .filter(pl.col("n") >= 60)
        .sort("hit", descending=True)
    )
    print(f"{'theme':<20}{'n':>7}{'hit':>8}{'MAE_med':>9}")
    for r in g.iter_rows(named=True):
        print(f"{str(r['theme']):<20}{r['n']:>7}{r['hit']:>8.1%}{r['mae']:>9.1%}")

    print("\n" + "=" * 95)
    print("D. WITHIN bottom_forming: sector vs broad, and the deep-dip refusal")
    print("=" * 95)
    print(hdr)
    print("-" * 95)
    for c, name in [("sector", "category = sector"), ("broad", "category = broad")]:
        report(bf2.filter(pl.col("category") == c), name)
    report(
        bf2.filter(pl.col("worst_dn") >= -0.03) if "worst_dn" in bf2.columns else bf2,
        "sector+broad, dip<=3%",
    )

    print("\n" + "=" * 95)
    print("E. the user's exact rule inside bottom_forming: -2%~-4% entry, 1.5% target")
    print("=" * 95)
    print(hdr)
    print("-" * 95)
    report(bf.filter(pl.col("worst_dn") >= -0.04), "dip -2~-4% (his band)")
    report(bf.filter((pl.col("worst_dn") >= -0.04) & (pl.col("S") < 0.90)), "dip -2~-4% & S<0.90")

    print("\n" + "=" * 95)
    print("F. WITHIN bottom_forming: by ETF share change (the real 'clearance' measure)")
    print("=" * 95)
    sh = (
        pl.read_parquet("data/etf_shares/etf_shares.parquet", columns=["symbol", "date", "shares"])
        .sort(["symbol", "date"])
        .with_columns(pl.col("shares").shift(20).over("symbol").alias("sh20"))
        .with_columns((pl.col("shares") / pl.col("sh20") - 1).alias("D"))
        .select(["symbol", "date", "D"])
    )
    b3 = bf.join(sh, on=["symbol", "date"], how="left").filter(
        pl.col("D").is_not_null() & (pl.col("D").abs() <= 0.5)
    )
    print(hdr)
    print("-" * 95)
    for lo, hi, name in [
        (-0.50, -0.03, "D < -3% (heavy redemption)"),
        (-0.03, 0.0, "D -3~0%"),
        (0.0, 0.03, "D 0~+3%"),
        (0.03, 0.50, "D > +3% (creation)"),
    ]:
        report(b3.filter((pl.col("D") >= lo) & (pl.col("D") < hi)), name)
    report(b3, "all with share data")
    print("\n  cross-tab: dip<=3% x D-sign")
    for lo, hi, dname in [(0.0, 0.5, "D>0"), (-0.5, 0.0, "D<0")]:
        s = b3.filter(
            (pl.col("worst_dn") >= -0.03) & (pl.col("D") >= lo) & (pl.col("D") < hi)
        )
        report(s, f"  dip<=3% & {dname}")


if __name__ == "__main__":
    main()
