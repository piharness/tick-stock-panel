"""股票类 ETF 日内涨幅止盈阈值研究（日K 口径）。

规则（底仓倒T，先卖后买）：
    - 当日 high_pct >= x  => 触发卖出，成交价 = max(x, open_pct)（开盘已超阈值只能按开盘价）
    - 收盘按 close_pct 买回
    - 单次收益 bp = (sell_pct - close_pct) * 1e4；未触发则当日不操作（0）

关键：只止盈不止损的「已实现胜率」恒高，不能当收益。主指标是 bp/次、累计 bp、t 值与卖飞率。
"""
from __future__ import annotations

import glob
import sys
from datetime import date
from pathlib import Path

import polars as pl

DAILY = Path("data/.scratch/etf_tp/daily")
GRID = [0.003, 0.005, 0.008, 0.010, 0.012, 0.015, 0.020, 0.025, 0.030, 0.040]
COST_BP = 2.0  # 双边佣金 + 冲击，单位 bp


def load() -> pl.DataFrame:
    files = sorted(glob.glob(str(DAILY / "*.parquet")))
    df = pl.concat([pl.read_parquet(f) for f in files], how="vertical")
    df = df.with_columns(pl.col("date").str.to_date("%Y-%m-%d"))
    df = df.sort(["symbol", "date"])
    df = df.with_columns(
        pl.col("close").shift(1).over("symbol").alias("prev_close"),
    )
    df = df.filter(
        pl.col("prev_close").is_not_null()
        & (pl.col("prev_close") > 0)
        & (pl.col("volume") > 0)
        & (pl.col("open") > 0)
        & (pl.col("high") > 0)
    )
    df = df.with_columns(
        (pl.col("open") / pl.col("prev_close") - 1).alias("open_pct"),
        (pl.col("high") / pl.col("prev_close") - 1).alias("high_pct"),
        (pl.col("low") / pl.col("prev_close") - 1).alias("low_pct"),
        (pl.col("close") / pl.col("prev_close") - 1).alias("close_pct"),
    )
    # 疑似除息/不可解释的整体下移日：开盘与最高同时显著低于前收 —— 不作为可交易样本
    bad = (pl.col("open_pct") < -0.015) & (pl.col("high_pct") < -0.010) & (pl.col("low_pct") < -0.015)
    df = df.with_columns(bad.alias("suspect_gap"))
    return df.filter(~pl.col("suspect_gap"))


def grid_stats(df: pl.DataFrame, label: str) -> pl.DataFrame:
    rows = []
    for x in GRID:
        trig = pl.col("high_pct") >= x
        sell = pl.when(pl.col("open_pct") >= x).then(pl.col("open_pct")).otherwise(x)
        g = df.with_columns(
            trig.alias("trig"),
            (sell - pl.col("close_pct")).alias("raw_ret"),
            sell.alias("sell_pct"),
        ).with_columns((pl.col("raw_ret") * 1e4 - COST_BP).alias("ret_bp"))
        t = g.filter(pl.col("trig"))
        n = t.height
        if n == 0:
            rows.append({"label": label, "x": x, "n": 0, "trig_days": 0, "per_day_trig": 0.0,
                         "mean_bp": 0.0, "t": 0.0, "sum_bp": 0.0, "win_rate": 0.0, "sell_fly": 0.0})
            continue
        mean_bp = t["ret_bp"].mean()
        std = t["ret_bp"].std()
        tstat = mean_bp / (std / (n ** 0.5)) if std and n > 2 else 0.0
        rows.append(
            {
                "label": label,
                "x": x,
                "n": n,
                "trig_days": n,
                "per_day_trig": n / g.height,
                "mean_bp": round(mean_bp, 2),
                "t": round(tstat, 2),
                "sum_bp": round(t["ret_bp"].sum(), 0),
                "win_rate": round((t["ret_bp"] > 0).mean() * 100, 1),
                "sell_fly": round((t["close_pct"] > t["sell_pct"]).mean() * 100, 1),
            }
        )
    return pl.DataFrame(rows)


def main() -> None:
    df = load()
    print(f"样本: {df.height} 只日 {df['symbol'].n_unique()} 只ETF "
          f"{df['date'].min()} ~ {df['date'].max()}")

    D = date
    segs = {
        "全样本": (df["date"].min(), df["date"].max()),
        "2024": (D(2024, 1, 1), D(2024, 12, 31)),
        "2025": (D(2025, 1, 1), D(2025, 12, 31)),
        "2026": (D(2026, 1, 1), D(2026, 12, 31)),
        "近两年": (D(2024, 1, 1), D(2026, 12, 11)),
    }
    out = []
    for name, (a, b) in segs.items():
        sub = df.filter((pl.col("date") >= a) & (pl.col("date") <= b))
        if sub.height == 0:
            continue
        out.append(grid_stats(sub, name))
    res = pl.concat(out)
    res.write_parquet("data/.scratch/etf_tp/grid_stats.parquet")

    for name in segs:
        r = res.filter(pl.col("label") == name)
        if r.height == 0:
            continue
        print(f"\n=== {name} ===")
        print(r.select(["x", "trig_days", "per_day_trig", "mean_bp", "t", "sum_bp", "win_rate", "sell_fly"]))
    # 单只：512400
    one = df.filter(pl.col("symbol") == "512400.SH")
    r = grid_stats(one, "512400.SH")
    r.write_parquet("data/.scratch/etf_tp/grid_512400.parquet")
    print("\n=== 512400.SH 全历史 ===")
    print(r.select(["x", "trig_days", "per_day_trig", "mean_bp", "t", "sum_bp", "win_rate", "sell_fly"]))


if __name__ == "__main__":
    main()
