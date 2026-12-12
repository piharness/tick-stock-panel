"""补充分析：
A) 按 20 日波动率归一化的阈值网格（x = k * sigma_20d），解决不同 ETF 波动不同不可比的问题；
B) 触达后到收盘的「继续漂移」按季度序列，观察日内动量延续是否随年份变化（量化占比上升的代理）。
"""
from __future__ import annotations

import glob
from datetime import date
from pathlib import Path

import polars as pl

DAILY = Path("data/.scratch/etf_tp/daily")
KS = [0.3, 0.5, 0.8, 1.0, 1.2, 1.5, 2.0, 2.5]
COST_BP = 2.0


def load() -> pl.DataFrame:
    files = sorted(glob.glob(str(DAILY / "*.parquet")))
    df = pl.concat([pl.read_parquet(f) for f in files], how="vertical")
    df = df.with_columns(pl.col("date").str.to_date("%Y-%m-%d")).sort(["symbol", "date"])
    df = df.with_columns(pl.col("close").shift(1).over("symbol").alias("prev_close"))
    df = df.filter(
        pl.col("prev_close").is_not_null() & (pl.col("prev_close") > 0)
        & (pl.col("volume") > 0) & (pl.col("open") > 0) & (pl.col("high") > 0)
    )
    df = df.with_columns(
        (pl.col("open") / pl.col("prev_close") - 1).alias("open_pct"),
        (pl.col("high") / pl.col("prev_close") - 1).alias("high_pct"),
        (pl.col("low") / pl.col("prev_close") - 1).alias("low_pct"),
        (pl.col("close") / pl.col("prev_close") - 1).alias("close_pct"),
    )
    df = df.filter(~((pl.col("open_pct") < -0.015) & (pl.col("high_pct") < -0.010)))
    # 20 日已实现波动（用 close_pct 的 std，shift 1 避免当日信息）
    df = df.with_columns(
        pl.col("close_pct").shift(1).rolling_std(20, min_samples=15).over("symbol").alias("sigma"),
    )
    return df.filter(pl.col("sigma").is_not_null() & (pl.col("sigma") > 0))


def norm_grid(df: pl.DataFrame) -> pl.DataFrame:
    rows = []
    for k in KS:
        trig = pl.col("high_pct") >= k * pl.col("sigma")
        sell = pl.when(pl.col("open_pct") >= k * pl.col("sigma")).then(pl.col("open_pct")).otherwise(k * pl.col("sigma"))
        g = df.with_columns(trig.alias("trig"), sell.alias("sell_pct")).with_columns(
            ((pl.col("sell_pct") - pl.col("close_pct")) * 1e4 - COST_BP).alias("ret_bp")
        )
        t = g.filter(pl.col("trig"))
        n = t.height
        rows.append(
            {
                "k": k,
                "n": n,
                "trigger_rate": round(n / g.height, 3),
                "mean_bp": round(t["ret_bp"].mean(), 2),
                "t": round(t["ret_bp"].mean() / (t["ret_bp"].std() / (n ** 0.5)), 2),
                "win_rate": round((t["ret_bp"] > 0).mean() * 100, 1),
                "sum_bp": round(t["ret_bp"].sum(), 0),
            }
        )
        if k == 1.0:
            g.write_parquet("data/.scratch/etf_tp/norm_k1.parquet")
    return pl.DataFrame(rows)


def quarterly_drift(df: pl.DataFrame) -> pl.DataFrame:
    """x=1% 固定阈值：触达后到收盘的额外漂移（bp），按季度。"""
    x = 0.010
    g = df.with_columns(
        (pl.col("high_pct") >= x).alias("trig"),
        (pl.col("high_pct") < x).alias("no_trig"),
        pl.when(pl.col("open_pct") >= x).then(pl.col("open_pct")).otherwise(x).alias("sell_pct"),
    ).filter(pl.col("trig") | pl.col("no_trig"))
    g = g.with_columns(
        pl.col("date").dt.strftime("%YQ%q").alias("q"),
    )
    trig = g.filter(pl.col("trig")).with_columns(
        ((pl.col("close_pct") - pl.col("sell_pct")) * 1e4).alias("drift_bp")
    )
    return (
        trig.group_by("q")
        .agg(
            pl.len().alias("n"),
            pl.col("drift_bp").mean().round(1).alias("drift_bp"),
            (pl.col("close_pct") > pl.col("sell_pct")).mean().round(3).alias("sell_fly"),
        )
        .sort("q")
    )


def main() -> None:
    df = load()
    print(df.height, df["symbol"].n_unique(), df["date"].min(), df["date"].max())
    recent = df.filter((pl.col("date") >= date(2024, 1, 1)))
    print("\n=== 近两年 按波动归一化 (x = k*sigma20) ===")
    r = norm_grid(recent)
    print(r)
    r.write_parquet("data/.scratch/etf_tp/norm_grid.parquet")

    print("\n=== 分年 归一化 k=1.0 ===")
    for y in (2024, 2025, 2026):
        sub = df.filter((pl.col("date") >= date(y, 1, 1)) & (pl.col("date") <= date(y, 12, 31)))
        k = 1.0
        trig = pl.col("high_pct") >= k * pl.col("sigma")
        sell = pl.when(pl.col("open_pct") >= k * pl.col("sigma")).then(pl.col("open_pct")).otherwise(k * pl.col("sigma"))
        t = sub.with_columns(trig.alias("trig"), sell.alias("sell_pct")).with_columns(
            ((pl.col("sell_pct") - pl.col("close_pct")) * 1e4 - COST_BP).alias("ret_bp")
        ).filter(pl.col("trig"))
        print(y, "n=", t.height, "mean_bp=", round(t["ret_bp"].mean(), 2),
              "t=", round(t["ret_bp"].mean() / (t["ret_bp"].std() / (t.height ** 0.5)), 2))

    print("\n=== x=1% 触达后漂移 按季度 ===")
    q = quarterly_drift(df.filter(pl.col("date") >= date(2021, 1, 1)))
    print(q)


if __name__ == "__main__":
    main()
