"""构建全历史市场广度面板（2005-01 起），供结构性反转研究使用。

口径：
  - 收益用 enriched 的复权 close / 前一日 close；停牌超过 40 个自然日的跨段收益置空
    （否则会把 3 年停牌复牌当成一天 +300%）。
  - 广度按「当日有有效收益的股票」为分母，不用固定成分，避免存续偏差之外再叠加成分偏差。
  - 涨停/连板直接读 enriched 的 consecutive_limit_ups（>=1 即当日涨停），与 regime 同源。
  - 等权指数 = 全市场等权日收益复利，仅作广度代理；不是可交易指数。
  - 指数（沪深300/上证）来自 backfill 全历史，用于计算位置、均线、波动。

输出 data/regime_breadth/part.parquet（派生研究产物，不入库）。
"""
from __future__ import annotations

import glob
import sys
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = DATA / "regime_breadth" / "part.parquet"

COLS = [
    "symbol", "date", "open", "high", "low", "close", "amount", "turnover_rate",
    "consecutive_limit_ups", "consecutive_limit_downs",
]


def build() -> pl.DataFrame:
    files = sorted(glob.glob(str(DATA / "kline_daily_enriched" / "date=*" / "part.parquet")))
    if not files:
        raise SystemExit("no enriched partitions")
    print(f"partitions={len(files)}", flush=True)
    t0 = time.time()
    df = (
        pl.scan_parquet(files, extra_columns="ignore")
        .select(COLS)
        .collect()
        .sort(["symbol", "date"])
    )
    print(f"rows={df.height} load={time.time()-t0:.1f}s", flush=True)

    df = df.with_columns([
        pl.col("close").shift(1).over("symbol").alias("prev_close"),
        pl.col("date").shift(1).over("symbol").alias("prev_date"),
    ]).with_columns(
        (pl.col("close") / pl.col("prev_close") - 1).alias("ret_raw"),
        (pl.col("date") - pl.col("prev_date")).dt.total_days().alias("gap_days"),
    ).with_columns(
        pl.when((pl.col("gap_days").is_null()) | (pl.col("gap_days") > 40))
        .then(None).otherwise(pl.col("ret_raw")).alias("ret")
    )

    df = df.with_columns([
        pl.col("close").rolling_mean(20, min_samples=15).over("symbol").alias("ma20"),
        pl.col("close").rolling_mean(60, min_samples=45).over("symbol").alias("ma60"),
        pl.col("high").rolling_max(60, min_samples=45).shift(1).over("symbol").alias("hi60_prev"),
        pl.col("low").rolling_min(60, min_samples=45).shift(1).over("symbol").alias("lo60_prev"),
        pl.col("amount").rolling_mean(20, min_samples=15).shift(1).over("symbol").alias("amt20_prev"),
        pl.col("consecutive_limit_ups").shift(1).over("symbol").alias("lu_prev"),
    ])

    # 主板 10% / 创业板科创板 20% / ST 5% —— 用 |ret| 分档统计「准涨跌停」，
    # 只作广度补充；主判据仍用 consecutive_limit_ups。
    day = df.group_by("date").agg([
        pl.len().alias("n"),
        pl.col("ret").is_not_null().sum().alias("n_ret"),
        (pl.col("ret") > 0).sum().alias("up"),
        (pl.col("ret") < 0).sum().alias("down"),
        (pl.col("ret") >= 0.095).sum().alias("big_up"),
        (pl.col("ret") <= -0.095).sum().alias("big_down"),
        pl.col("ret").mean().alias("ew_ret"),
        pl.col("ret").median().alias("med_ret"),
        pl.col("ret").std().alias("disp"),
        (pl.col("close") > pl.col("ma20")).mean().alias("above20"),
        (pl.col("close") > pl.col("ma60")).mean().alias("above60"),
        (pl.col("close") >= pl.col("hi60_prev")).mean().alias("new60_hi"),
        (pl.col("close") <= pl.col("lo60_prev")).mean().alias("new60_lo"),
        pl.col("amount").sum().alias("amount"),
        pl.col("turnover_rate").mean().alias("turnover"),
        (pl.col("consecutive_limit_ups") >= 1).sum().alias("limit_up"),
        (pl.col("consecutive_limit_ups") >= 2).sum().alias("ge2"),
        (pl.col("consecutive_limit_ups") >= 3).sum().alias("ge3"),
        pl.col("consecutive_limit_ups").max().alias("max_consec"),
        (pl.col("consecutive_limit_downs") >= 1).sum().alias("limit_down"),
        ((pl.col("consecutive_limit_ups") >= 1) & (pl.col("lu_prev") == 0)).sum().alias("first_board"),
        ((pl.col("consecutive_limit_ups") >= 1) & (pl.col("lu_prev") >= 1)).sum().alias("cont_board"),
        # 炸板代理：盘中涨幅接近涨停、收盘未封 —— 用 raw 涨幅近似（复权不影响日涨幅）
        ((pl.col("high") / pl.col("prev_close") - 1 >= 0.095) & (pl.col("ret") < 0.09)).sum().alias("broken_like"),
        (pl.col("amount") / pl.col("amt20_prev")).median().alias("amt_ratio_med"),
    ]).sort("date")

    day = day.with_columns([
        (pl.col("up") / (pl.col("up") + pl.col("down"))).alias("up_ratio"),
        (pl.col("ew_ret") + 1).cum_prod().alias("ew_index"),
        (pl.col("amount") / pl.col("amount").rolling_mean(20, min_samples=15).shift(1)).alias("amt_ratio"),
        pl.col("above20").rolling_mean(5, min_samples=4).alias("above20_ma5"),
        pl.col("limit_up").rolling_mean(20, min_samples=10).shift(1).alias("limit_up_ma20_prev"),
        pl.col("med_ret").rolling_mean(5, min_samples=4).alias("med_ret_ma5"),
    ])

    # 指数：位置与趋势
    idx = pl.read_parquet(DATA / "backfill_20261117" / "index_daily_full.parquet",
                          columns=["symbol", "date", "open", "close", "high", "low", "amount"])
    # 全历史回填只到 2026-11-17；近端用实盘分区续上，否则最后 8 天的位置/均线全是空。
    live_files = sorted(glob.glob(str(DATA / "kline_index_daily" / "date=*" / "part.parquet")))
    if live_files:
        live = (
            pl.scan_parquet(live_files, extra_columns="ignore")
            .select(["symbol", "date", "open", "close", "high", "low", "amount"])
            .collect()
        )
        live = live.filter(pl.col("date") > idx["date"].max())
        idx = pl.concat([idx, live], how="vertical_relaxed")
    idx = idx.filter(pl.col("symbol").is_in(["000300.SH", "000001.SH", "000852.SH", "399006.SZ"]))
    idx = idx.sort(["symbol", "date"]).with_columns([
        (pl.col("close") / pl.col("close").shift(1).over("symbol") - 1).alias("idx_ret"),
        (pl.col("open") / pl.col("close").shift(1).over("symbol") - 1).alias("idx_gap"),
        (pl.col("close") / pl.col("open") - 1).alias("idx_id"),
        pl.col("close").rolling_mean(20, min_samples=15).over("symbol").alias("idx_ma20"),
        pl.col("close").rolling_mean(60, min_samples=45).over("symbol").alias("idx_ma60"),
        pl.col("close").rolling_max(250, min_samples=120).over("symbol").alias("idx_hi250"),
        pl.col("close").rolling_min(250, min_samples=120).over("symbol").alias("idx_lo250"),
        (pl.col("close").pct_change().rolling_std(20) * (250 ** 0.5)).over("symbol").alias("idx_vol20"),
    ])
    idx = idx.with_columns([
        (pl.col("close") / pl.col("idx_ma20") - 1).alias("idx_dist20"),
        (pl.col("close") / pl.col("idx_ma60") - 1).alias("idx_dist60"),
        ((pl.col("close") - pl.col("idx_lo250")) / (pl.col("idx_hi250") - pl.col("idx_lo250"))).alias("idx_pos250"),
        (pl.col("idx_ret").rolling_sum(60).over("symbol")).alias("idx_r60"),
    ])

    hs = idx.filter(pl.col("symbol") == "000300.SH").select([
        "date",
        pl.col("idx_ret").alias("hs300_ret"),
        pl.col("idx_gap").alias("hs300_gap"),
        pl.col("idx_id").alias("hs300_id"),
        pl.col("idx_dist20").alias("hs300_dist20"),
        pl.col("idx_dist60").alias("hs300_dist60"),
        pl.col("idx_pos250").alias("hs300_pos250"),
        pl.col("idx_r60").alias("hs300_r60"),
        pl.col("idx_vol20").alias("hs300_vol20"),
        pl.col("idx_hi250").alias("hs300_hi250"),
        pl.col("idx_lo250").alias("hs300_lo250"),
    ])
    sh = idx.filter(pl.col("symbol") == "000001.SH").select([
        "date",
        pl.col("idx_ret").alias("sh_ret"),
        pl.col("idx_pos250").alias("sh_pos250"),
        pl.col("idx_r60").alias("sh_r60"),
    ])
    out = day.join(hs, on="date", how="left").join(sh, on="date", how="left")
    return out


def main() -> int:
    out = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    out.write_parquet(OUT)
    print(f"saved {OUT} rows={out.height} cols={out.width}")
    print(out.tail(3).select(["date", "n", "up_ratio", "above20", "limit_up", "amount", "hs300_pos250"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
