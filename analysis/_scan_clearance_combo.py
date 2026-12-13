"""Scan the live ETF universe for the "dry-up + share creation" combination.

Conditions (in order of importance established in
docs/etf-clearance-tail-insurance-20261213.md):
  1. price position (first order): r20 not already up
  2. dry-up        : S = a20/a60 <= threshold
  3. share creation: D = 20d share change > 0
  4. liquidity     : amount >= floor, so the position is actually fillable

Read-only, prints tables. Writes JSON to data/.scratch/clearance_combo/.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

KLINE = "data/kline_etf_enriched/date=*/part.parquet"
SHARES = "data/etf_shares/etf_shares.parquet"
OUT = Path("data/.scratch/clearance_combo")


def snapshot() -> pl.DataFrame:
    px = (
        pl.scan_parquet(KLINE, hive_partitioning=False)
        .select(["symbol", "date", "change_pct", "amount", "high", "low", "close"])
        .filter(pl.col("change_pct").is_not_null() & (pl.col("amount") > 0))
        .collect(streaming=True)
        .sort(["symbol", "date"])
    )
    df = px.with_columns(pl.col("change_pct").clip(-0.25, 0.25).alias("chg"))
    df = df.with_columns(pl.col("chg").log1p().cum_sum().over("symbol").alias("cum"))
    df = df.with_columns(
        pl.col("amount").rolling_mean(20).over("symbol").alias("a20"),
        pl.col("amount").rolling_mean(60).over("symbol").alias("a60"),
        pl.col("chg").rolling_std(20).over("symbol").alias("vol20"),
        pl.col("cum").shift(5).over("symbol").alias("cum5"),
        pl.col("cum").shift(20).over("symbol").alias("cum20"),
        pl.col("cum").shift(60).over("symbol").alias("cum60"),
        pl.col("high").rolling_max(20).over("symbol").alias("h20"),
        pl.col("low").rolling_min(20).over("symbol").alias("l20"),
        pl.col("high").rolling_max(60).over("symbol").alias("h60"),
        pl.col("amount").alias("amt"),
        pl.col("cum").cum_count().over("symbol").alias("i"),
    )
    df = df.with_columns(
        (pl.col("a20") / pl.col("a60")).alias("S"),
        ((pl.col("cum") - pl.col("cum5")).exp() - 1).alias("r5"),
        ((pl.col("cum") - pl.col("cum20")).exp() - 1).alias("r20"),
        ((pl.col("cum") - pl.col("cum60")).exp() - 1).alias("r60"),
        ((pl.col("high") - pl.col("low")) / pl.col("close").shift(1).over("symbol")).alias("amp"),
    )
    last = df.group_by("symbol").agg(pl.all().last()).filter(pl.col("i") >= 60)

    sh = pl.read_parquet(SHARES, columns=["symbol", "date", "name", "shares"]).sort(
        ["symbol", "date"]
    )
    sh = sh.with_columns(pl.col("shares").shift(20).over("symbol").alias("sh20"))
    sh = sh.group_by("symbol").agg(
        pl.col("shares").last().alias("shares"),
        pl.col("sh20").last().alias("sh20"),
        pl.col("name").last().alias("name"),
        pl.col("date").last().alias("sh_date"),
    )
    sh = sh.with_columns((pl.col("shares") / pl.col("sh20") - 1).alias("D"))

    out = last.join(sh, on="symbol", how="left")
    # 20d range position: where price sits inside its own 20d band
    out = out.with_columns(
        ((pl.col("close") - pl.col("l20")) / (pl.col("h20") - pl.col("l20"))).alias("pos20"),
        ((pl.col("close") - pl.col("l20")) / pl.col("l20")).alias("up_from_low"),
        ((pl.col("h60") - pl.col("close")) / pl.col("close")).alias("down_from_high"),
    )
    return out


def fmt(df: pl.DataFrame, cols: list[str], n: int = 40) -> str:
    sel = df.head(n).select(cols)
    hdr = "".join(f"{c:>11}" for c in cols)
    lines = [hdr]
    for r in sel.iter_rows():
        cells = []
        for c, v in zip(cols, r):
            if isinstance(v, float):
                if c in ("S",):
                    cells.append(f"{v:>11.3f}")
                elif c in ("amount",):
                    cells.append(f"{v/1e8:>10.2f}亿")
                else:
                    cells.append(f"{v:>10.1%} ")
            else:
                cells.append(f"{str(v):>11}")
        lines.append("".join(cells))
    return "\n".join(lines)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    df = snapshot()
    d0 = df["date"].max()
    print(f"as of {d0}  |  ETFs with >=60 sessions and share data: {df.filter(pl.col('D').is_not_null()).height}")

    # tradability floor; drop bond / money-market / commodity-cash products,
    # tag cross-border separately (FX + quota distort share flows)
    base = df.filter(
        (pl.col("amount") >= 3e7)
        & pl.col("D").is_not_null()
        & pl.col("S").is_not_null()
        & (pl.col("amp") >= 0.004)
        & pl.col("vol20").is_not_null()
        & (pl.col("vol20") >= 0.004)
        & ~pl.col("name").str.contains("债|货币|国开|现金")
    ).with_columns(
        pl.col("name").str.contains("纳指|标普|日经|港股|恒生|德国|法国|东南亚|沙特|越南|海外|全球|中概").alias("xborder")
    )
    print(f"with amount>=0.3亿, equity-like, ex-bond: {base.height} (cross-border {base['xborder'].sum()})")

    print("\n" + "=" * 108)
    print("A. DRY-UP + SHARE CREATION, domestic equity only (S<=0.90, D>=+1%, r20<=+3%)")
    print("=" * 108)
    t1 = base.filter(
        ~pl.col("xborder") & (pl.col("S") <= 0.90) & (pl.col("D") >= 0.01) & (pl.col("r20") <= 0.03)
    ).sort(["D"], descending=True)
    print(fmt(t1, ["symbol", "name", "S", "D", "r20", "r60", "pos20", "amp", "amount"], 20) if t1.height else "  (none)")

    print("\n" + "=" * 108)
    print("B. SHARE CREATION alone, top 12 domestic (any S, r20<=+3%) -- finds the big-flow names")
    print("=" * 108)
    tb = base.filter(~pl.col("xborder") & (pl.col("D") >= 0.05) & (pl.col("r20") <= 0.03)).sort(
        ["D"], descending=True
    )
    print(fmt(tb, ["symbol", "name", "S", "D", "r20", "r60", "pos20", "amp", "amount"], 12))

    print("\n" + "=" * 108)
    print("C. BIG CREATION but PRICE ALREADY UP (r20>+8%) -- the chasing trap to avoid")
    print("=" * 108)
    tc = base.filter(~pl.col("xborder") & (pl.col("D") >= 0.05) & (pl.col("r20") > 0.08)).sort(
        ["D"], descending=True
    )
    print(fmt(tc, ["symbol", "name", "S", "D", "r20", "r60", "pos20", "amp", "amount"], 10) if tc.height else "  (none)")
    t2 = t1

    print("\n" + "=" * 108)
    print("CONTROL  dry-up but shares REDEEMING (S<=0.85, D<=-1%)  -- the trap")
    print("=" * 108)
    ctl = base.filter((pl.col("S") <= 0.85) & (pl.col("D") <= -0.01)).sort(["D"])
    print(fmt(ctl, ["symbol", "name", "S", "D", "r20", "r60", "pos20", "amp", "amount"], 15))

    print("\n" + "=" * 108)
    print("CONTROL  shares CREATING but tape still ACTIVE (S>=1.1, D>=+1%) -- chasing")
    print("=" * 108)
    ctl2 = base.filter((pl.col("S") >= 1.1) & (pl.col("D") >= 0.01)).sort(["D"], descending=True)
    print(fmt(ctl2, ["symbol", "name", "S", "D", "r20", "r60", "pos20", "amp", "amount"], 15))

    payload = {
        "as_of": str(d0),
        "tier1": t1.select(["symbol", "name", "S", "D", "r20", "r60", "pos20", "amp", "amount"]).to_dicts(),
        "tier2": t2.select(["symbol", "name", "S", "D", "r20", "r60", "pos20", "amp", "amount"]).to_dicts()[:40],
        "control_redeem": ctl.select(["symbol", "name", "S", "D", "r20"]).to_dicts()[:20],
        "control_chasing": ctl2.select(["symbol", "name", "S", "D", "r20"]).to_dicts()[:20],
    }
    (OUT / "scan.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\njson -> {OUT/'scan.json'}")


if __name__ == "__main__":
    main()
