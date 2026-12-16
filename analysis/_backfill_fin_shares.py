"""把 backfill 包的时点股本流水并入 canonical `financials/shares/part.parquet`。

现状：canonical `data/financials/shares/` 为空（同步路径 shares 0 行），
`share_capital.load_share_history` 只能退回到 instruments 的最新股本。
`data/backfill_20261117/fin_shares.parquet` 有 1979 起 174,106 行 / 5,891 只的
股本变动流水（`end_date` 生效日，单位：股）。

映射：
  - period_end   = end_date（生效日）
  - announce_date = null（share_capital 会回退用 period_end 作为可用日）
  - float_shares = unlimited_shares（流通股本，单位股）
  - total_shares/limited_shares/listed_a_shares/limited_a_shares/change_reason 原样保留

落盘前用 instruments 的最新总股本/流通股本做独立对账（单位错一个量级会立刻暴露）。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("TICK_DATA_DIR", str(ROOT / "data"))
DATA = Path(os.environ["TICK_DATA_DIR"])
SRC = DATA / "backfill_20261117" / "fin_shares.parquet"
OUT = DATA / "financials" / "shares" / "part.parquet"


def build() -> pl.DataFrame:
    src = pl.read_parquet(SRC)
    return (
        src.with_columns(
            pl.col("end_date").cast(pl.Date).alias("period_end"),
            pl.lit(None, dtype=pl.Date).alias("announce_date"),
        )
        .select([
            "symbol", "period_end", "announce_date", "total_shares",
            pl.col("unlimited_shares").alias("float_shares"),
            "limited_shares", "listed_a_shares", "limited_a_shares",
            "change_reason",
        ])
        .filter(pl.col("symbol").is_not_null() & pl.col("period_end").is_not_null())
        .unique(subset=["symbol", "period_end"], keep="last")
        .sort(["symbol", "period_end"])
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    df = build()
    inst = pl.read_parquet(DATA / "instruments" / "instruments.parquet",
                           columns=["symbol", "total_shares", "float_shares"])
    latest = df.sort(["symbol", "period_end"]).group_by("symbol").last()
    cmp = inst.join(latest, on="symbol", how="inner", suffix="_hist")
    cmp = cmp.filter(
        (pl.col("total_shares") > 0) & (pl.col("total_shares_hist") > 0)
    ).with_columns(
        (pl.col("total_shares") / pl.col("total_shares_hist")).alias("ratio"),
    )
    near = cmp.filter((pl.col("ratio") - 1).abs() <= 0.02).height
    print(f"rows={df.height:,} symbols={df['symbol'].n_unique()} "
          f"range={df['period_end'].min()}..{df['period_end'].max()}")
    print(f"latest total_shares vs instruments within 2%: {near}/{cmp.height}")
    if cmp.height and near / cmp.height < 0.8:
        print("!! 股本单位/口径对不上，拒绝写入")
        return 1
    if not args.apply:
        print("[dry-run] 未写盘")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_name(OUT.name + ".tmp")
    df.write_parquet(tmp)
    os.replace(tmp, OUT)
    print(f"written {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
