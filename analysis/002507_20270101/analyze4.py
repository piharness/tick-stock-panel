"""同业横截面检验：调味发酵品 15 只，PB 历史分位 → 未来 250 日超额收益。"""
from __future__ import annotations

from pathlib import Path

import polars as pl

ROOT = Path(r"D:\DSH\tick-stock-panel")
DATA = ROOT / "data"
ASHARE = Path(r"D:\DSH\A-Share\Data")
HERE = Path(__file__).resolve().parent


def main():
    peers = pl.read_parquet(HERE / "peer_list.parquet")
    codes = [s.split(".")[0] for s in peers["symbol"].to_list()]
    idx = pl.read_parquet(ASHARE / "daily" / "index" / "000932_CSI.parquet").with_columns(
        pl.col("date").cast(pl.Date)).select(["date", pl.col("close").alias("idx")]).sort("date")
    idx = idx.with_columns((pl.col("idx") / pl.col("idx").shift(250) - 1).alias("idx_fwd250"))

    frames = []
    for c in codes:
        p = ASHARE / "panel" / f"{c}.parquet"
        if not p.exists():
            continue
        d = pl.read_parquet(p).with_columns(pl.col("date").cast(pl.Date)).sort("date")
        d = d.with_columns(
            (1 + pl.col("close_qfq").pct_change().fill_null(0)).cum_prod().alias("tr")
        ).with_columns(
            (pl.col("tr").shift(-250) / pl.col("tr") - 1).alias("fwd250"),
            pl.col("pb").rolling_quantile(0.05, window_size=750, min_samples=500).alias("pb_p05"),
            pl.col("pb").rolling_quantile(0.2, window_size=750, min_samples=500).alias("pb_p20"),
        )
        frames.append(d.select(["date", "pb", "pb_p05", "pb_p20", "fwd250"]).with_columns(pl.lit(c).alias("code")))
    allp = pl.concat(frames, how="vertical_relaxed")
    allp = allp.join(idx.select(["date", "idx_fwd250"]), on="date", how="left")
    allp = allp.with_columns(
        pl.when(pl.col("pb") <= pl.col("pb_p05")).then(pl.lit("PB<3年5%分位"))
        .when(pl.col("pb") <= pl.col("pb_p20")).then(pl.lit("5%-20%分位"))
        .otherwise(pl.lit("20%分位以上")).alias("bucket")
    ).with_columns((pl.col("fwd250") - pl.col("idx_fwd250")).alias("ex_fwd250"))

    print("样本股票数:", allp["code"].n_unique(), " 样本日:", allp.height)
    print("\n未来250日收益（绝对 / 相对中证消费）:")
    g = allp.filter(pl.col("fwd250").is_not_null()).group_by("bucket").agg(
        pl.len().alias("N"),
        (pl.col("fwd250").mean() * 100).round(1).alias("绝对均值%"),
        (pl.col("fwd250").median() * 100).round(1).alias("绝对中位%"),
        ((pl.col("fwd250") > 0).mean() * 100).round(1).alias("胜率%"),
        (pl.col("ex_fwd250").mean() * 100).round(1).alias("超额均值%"),
        ((pl.col("ex_fwd250") > 0).mean() * 100).round(1).alias("超额胜率%"),
    )
    print(g.to_pandas().to_string(index=False))

    # 002507 当前状态
    cur = allp.filter((pl.col("code") == "002507") & pl.col("date").is_not_null()).sort("date").tail(1)
    print("\n002507 末行:", cur.to_dicts())


if __name__ == "__main__":
    main()
