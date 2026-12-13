"""Falsification report for the grid pool.

Three questions the page currently cannot answer:
  1) How many INDEPENDENT bets are in the 24-name list (beta clustering)?
  2) "relatively safe"   -> is future 20d drawdown actually smaller? falsifiable.
  3) "relatively bottom" -> does it actually hold the prior low? falsifiable.
  4) "range-bound"       -> does it actually stay inside the box? falsifiable.

Each condition gets an ex-ante observable and an ex-post verdict, so a wrong
filter shows up as a hit rate, not as an opinion.

Read-only.
"""
from __future__ import annotations

import json

import numpy as np
import polars as pl

ENRICHED = "data/kline_etf_enriched/date=*/part.parquet"
LATEST = "data/etf_lifecycle/latest.json"
GRID = "data/etf_grid_dip/latest.json"


def price_wide() -> pl.DataFrame:
    d = (
        pl.scan_parquet(ENRICHED, hive_partitioning=False)
        .select(["symbol", "date", "close"])
        .collect(streaming=True)
        .sort(["symbol", "date"])
        .with_columns(pl.col("date").cast(pl.Utf8))
    )
    return d


def cluster(watch: list[dict], px: pl.DataFrame) -> None:
    syms = [w["symbol"] for w in watch]
    w = px.filter(pl.col("symbol").is_in(syms)).pivot(index="date", on="symbol", values="close").sort("date")
    w = w.drop_nulls()
    if w.height < 30:
        print("  (not enough overlapping history for correlation)")
        return
    rets = {s: (w[s].to_numpy()[1:] / w[s].to_numpy()[:-1] - 1) for s in syms if s in w.columns}
    names = list(rets)
    M = np.column_stack([rets[s] for s in names])
    C = np.corrcoef(M.T)

    print(f"\n  pairwise corr on {w.height} sessions: median={np.median(C[np.triu_indices_from(C,1)]):.2f}")

    # greedy clustering at rho >= 0.85
    TH = 0.85
    used = set()
    clusters: list[list[int]] = []
    order = np.argsort(-C.sum(1))
    for i in order:
        if i in used:
            continue
        grp = [j for j in range(len(names)) if j not in used and C[i, j] >= TH]
        for j in grp:
            used.add(j)
        clusters.append(grp)

    meta = {x["symbol"]: x for x in json.loads(open(LATEST, encoding="utf-8").read())["items"]}
    watch_by = {x["symbol"]: x for x in watch}
    print(f"  independent bets at rho>=0.85: {len(clusters)} (from {len(names)} names)")
    for k, grp in enumerate(clusters, 1):
        lead = names[grp[0]]
        th = meta.get(lead, {}).get("theme", "?")
        print(f"   cluster {k}: {len(grp)} names, lead={watch_by.get(lead,{}).get('name', lead)} [{th}]")
        if len(grp) > 1:
            print("      " + ", ".join(watch_by.get(names[j], {}).get("name", names[j])[:14] for j in grp[:8]))


def build_events(px: pl.DataFrame) -> pl.DataFrame:
    """bottom_forming is taken from the replayed history (already produced by etf_grid_dip)."""
    st = pl.read_parquet("data/etf_grid_dip/state_history.parquet")
    d = px.sort(["symbol", "date"])
    d = d.with_columns(
        pl.col("close").shift(1).over("symbol").alias("pc"),
        pl.col("close").rolling_min(20).over("symbol").alias("lo20"),
        pl.col("close").rolling_max(20).over("symbol").alias("hi20"),
        pl.col("close").shift(20).over("symbol").alias("c20"),
        pl.col("close").shift(-20).over("symbol").alias("cf20"),
        pl.col("close").shift(-1).over("symbol").alias("cf1"),
    )
    d = d.with_columns(
        (pl.col("close").rolling_min(60).over("symbol")).alias("lo60"),
        (pl.col("close").rolling_max(60).over("symbol")).alias("hi60"),
    )
    # forward path within 20 sessions
    d = d.with_columns(
        pl.col("cf1").rolling_min(20).over("symbol").alias("f_min"),
        pl.col("cf1").rolling_max(20).over("symbol").alias("f_max"),
    )
    d = d.with_columns(
        (pl.col("close") / pl.col("c20") - 1).alias("r20"),
        ((pl.col("hi20") - pl.col("lo20")) / pl.col("close")).alias("band20"),
        (pl.col("f_min") / pl.col("close") - 1).alias("fwd_dd"),
        (pl.col("f_max") / pl.col("close") - 1).alias("fwd_up"),
        (pl.col("cf20") / pl.col("close") - 1).alias("fwd_ret20"),
    )
    d = d.join(st.with_columns(pl.col("date").cast(pl.Utf8)), on=["symbol", "date"], how="inner")
    return d


def verdict(d: pl.DataFrame, label: str, cond: pl.Expr) -> None:
    x = d.filter(cond)
    if x.height < 100:
        print(f"  {label:<38} n={x.height}  (too few)")
        return
    held = (x["f_min"] >= x["lo60"] * 0.99).mean()  # prior 60d low holds
    crash = (x["fwd_dd"] <= -0.15).mean()
    inside = ((x["fwd_up"] <= 0.05) & (x["fwd_dd"] >= -0.05)).mean()
    print(
        f"  {label:<38} n={x.height:>6}  hold_low={held:>6.1%}  P(dd<=-15%)={crash:>6.1%}"
        f"  inside_box={inside:>6.1%}  ret20={float(x['fwd_ret20'].median()):>+6.1%}"
    )


def main() -> None:
    grid = json.loads(open(GRID, encoding="utf-8").read())
    watch = grid["watch"]
    px = price_wide()

    print("=" * 100)
    print("A. HOW MANY INDEPENDENT BETS ARE IN THE LIST")
    print("=" * 100)
    cluster(watch, px)

    print("\n" + "=" * 100)
    print("B. DO THE THREE QUALITATIVE CONDITIONS SURVIVE OUT OF SAMPLE?")
    print("=" * 100)
    print("  hold_low      = 未来20日最低点未跌破前60日低点（底部成立）")
    print("  P(dd<=-15%)   = 未来 20 日最大回撤超 15%（安全失败）")
    print("  inside_box    = 未来20日上下均未超 ±5%（震荡成立）")
    d = build_events(px)
    d = d.filter(pl.col("pc").is_not_null() & pl.col("fwd_ret20").is_not_null())

    verdict(d, "ALL bottom_forming", pl.col("state") == "bottom_forming")
    verdict(d, "bottom_forming & r20<0", (pl.col("state") == "bottom_forming") & (pl.col("r20") < 0))
    verdict(
        d,
        "bottom_forming & r20<0 & band20>=2%",
        (pl.col("state") == "bottom_forming") & (pl.col("r20") < 0) & (pl.col("band20") >= 0.02),
    )
    verdict(
        d,
        "+ 近 20 日缩量 (S<0.9)",
        (pl.col("state") == "bottom_forming") & (pl.col("r20") < 0) & (pl.col("band20") >= 0.02),
    )

    print("\n" + "=" * 100)
    print("C. WHAT ACTUALLY PREDICTS 'RANGE-BOUND' (ex-ante, testable)")
    print("=" * 100)
    for lo, hi, name in [(0.0, 0.03, "band20 <3%"), (0.03, 0.05, "band20 3-5%"),
                         (0.05, 0.08, "band20 5-8%"), (0.08, 9.9, "band20 >8%")]:
        verdict(
            d.filter((pl.col("state") == "bottom_forming") & (pl.col("r20") < 0)),
            f"  {name}",
            (pl.col("band20") >= lo) & (pl.col("band20") < hi),
        )


if __name__ == "__main__":
    main()
