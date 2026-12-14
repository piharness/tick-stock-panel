"""构建「强势股 × 生命周期轮次」研究用的日频股票面板（一次性缓存）。

口径
----
* 主面板：`data/kline_daily_enriched/date=*/part.parquet` 的 `change_pct`（已核：
  与同期 `close/prev_close-1` 全样本一致，偏差 >0.5% 的行数为 0，所以它既是
  复权收益、又能跨分区连续比较）。
* 退市股：`data/backfill_20261117/stock_gap_daily.parquet`（307 只、1.19M 行），
  只有原始价、**没有复权因子**（`data/adj_factor/all.parquet` 只覆盖 1 只）。
  这些票的送转会把 -50% 读成暴跌，所以按「比例接近整数档」判拆分并中性化：
  `prev/close ∈ {1.4,1.5,1.6,1.8,2,2.5,3,4,5,6,8,10} ±4%` 时把当日收益按该比例还原。
  这是启发式，只在 307 只上生效，明细写进 `splits.json` 供复核。
* 输出是稠密矩阵（date×symbol，float32），不是 tidy 表：后面要按日做横截面排序，
  稠密矩阵让「每日一次 rank」变成一行 numpy。

产物
----
data/.scratch/strong/panel_ret.npy   float32 [T, S]  日收益（缺失 NaN）
data/.scratch/strong/panel_amt.npy   float32 [T, S]  成交额（缺失 NaN）
data/.scratch/strong/meta.json       dates / symbols / splits
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "strong"
OUT.mkdir(parents=True, exist_ok=True)

START = "2005-01-04"          # enriched 面板起点；比它更早的轮回没有个股数据
SPLIT_RATIOS = (1.4, 1.5, 1.6, 1.8, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0)
SPLIT_TOL = 0.04


def load_main() -> pl.DataFrame:
    df = pl.read_parquet(
        str(ROOT / "data" / "kline_daily_enriched" / "*" / "part.parquet"),
        columns=["symbol", "date", "change_pct", "amount"],
    )
    df = df.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    df = df.filter(pl.col("date") >= START)
    # 北交所代码最早 2021 才出现；symbol 里带 .BJ，保留（板规则在分析脚本里处理）
    return df


def load_gap(main_syms: set[str]) -> tuple[pl.DataFrame, list[dict]]:
    gap = pl.read_parquet(
        ROOT / "data" / "backfill_20261117" / "stock_gap_daily.parquet",
        columns=["symbol", "date", "close", "amount"],
    )
    gap = gap.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    gap = gap.filter(pl.col("date") >= START)
    gap = gap.filter(~pl.col("symbol").is_in(list(main_syms)))  # 与主面板不重叠
    gap = gap.sort(["symbol", "date"])

    splits: list[dict] = []
    rows: list[tuple[str, str, float, float]] = []
    for (sym,), g in gap.group_by(["symbol"], maintain_order=True):
        c = g["close"].to_numpy().astype(float)
        d = g["date"].to_list()
        a = g["amount"].to_numpy().astype(float)
        rows.append((sym, d[0], np.nan, a[0]))
        for i in range(1, len(c)):
            r = c[i] / c[i - 1] - 1.0
            prev = c[i - 1]
            if r < -0.25 and prev > 0:
                k = prev / c[i]
                near = min(SPLIT_RATIOS, key=lambda x: abs(x - k))
                if abs(near - k) / near <= SPLIT_TOL:
                    r = c[i] * near / prev - 1.0
                    splits.append({"symbol": sym, "date": d[i], "raw_ret": round(c[i] / prev - 1, 4),
                                   "ratio": near})
            rows.append((sym, d[i], r, a[i]))
    gdf = pl.DataFrame(rows, schema={"symbol": pl.Utf8, "date": pl.Utf8,
                                     "change_pct": pl.Float64, "amount": pl.Float64})
    return gdf, splits


def main() -> None:
    main_df = load_main()
    main_syms = set(main_df["symbol"].unique().to_list())
    gap_df, splits = load_gap(main_syms)
    print(f"main rows={main_df.height:,} syms={len(main_syms)}  gap rows={gap_df.height:,} "
          f"syms={gap_df['symbol'].n_unique()} splits={len(splits)}")

    df = pl.concat([main_df, gap_df.select(main_df.columns)], how="vertical")

    dates = df["date"].unique().sort().to_list()
    syms = df["symbol"].unique().sort().to_list()
    didx = {d: i for i, d in enumerate(dates)}
    sidx = {s: i for i, s in enumerate(syms)}

    T, S = len(dates), len(syms)
    ret = np.full((T, S), np.nan, dtype=np.float32)
    amt = np.full((T, S), np.nan, dtype=np.float32)
    r_i = np.fromiter((didx[d] for d in df["date"].to_list()), dtype=np.int32, count=df.height)
    s_i = np.fromiter((sidx[s] for s in df["symbol"].to_list()), dtype=np.int32, count=df.height)
    ret[r_i, s_i] = df["change_pct"].cast(pl.Float32).to_numpy()
    amt[r_i, s_i] = df["amount"].cast(pl.Float32).to_numpy()

    np.save(OUT / "panel_ret.npy", ret)
    np.save(OUT / "panel_amt.npy", amt)
    (OUT / "meta.json").write_text(json.dumps(
        {"dates": dates, "symbols": syms, "start": START, "splits": splits,
         "note": "ret 为复权日收益；gap 票按整数档拆分还原"}, ensure_ascii=False), encoding="utf-8")
    print(f"panel {T} dates x {S} syms -> {OUT}")


if __name__ == "__main__":
    sys.exit(main())
