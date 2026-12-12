"""高阈值条件分析：日内最高涨幅达到 2%/3%/4%/5%/6%/8% 时，「卖掉」与「持有到收盘」的对比。

与「止盈阈值策略」不同，这里问的是条件收益：
    在「当天已经涨了 x%」的日子里，卖在 x% 相对收盘差多少。
口径：卖价 = max(x, 开盘涨幅)（跳空高开只能按开盘），基准 = 当日收盘；扣双边 2bp。
"""
from __future__ import annotations

import glob
from datetime import date
from pathlib import Path

import polars as pl

DAILY = Path("data/.scratch/etf_tp/daily")
THRESH = [0.02, 0.03, 0.04, 0.05, 0.06, 0.08, 0.10]
COST_BP = 2.0


def load() -> pl.DataFrame:
    files = sorted(glob.glob(str(DAILY / "*.parquet")))
    df = pl.concat([pl.read_parquet(f) for f in files], how="vertical")
    df = df.with_columns(pl.col("date").str.to_date("%Y-%m-%d")).sort(["symbol", "date"])
    df = df.with_columns(pl.col("close").shift(1).over("symbol").alias("pc"))
    df = df.filter(pl.col("pc").is_not_null() & (pl.col("pc") > 0) & (pl.col("volume") > 0))
    df = df.with_columns(
        (pl.col("open") / pl.col("pc") - 1).alias("o"),
        (pl.col("high") / pl.col("pc") - 1).alias("h"),
        (pl.col("low") / pl.col("pc") - 1).alias("l"),
        (pl.col("close") / pl.col("pc") - 1).alias("c"),
    )
    return df.filter(~((pl.col("o") < -0.015) & (pl.col("h") < -0.010)))


def stat(df: pl.DataFrame, label: str) -> pl.DataFrame:
    rows = []
    for x in THRESH:
        g = df.with_columns(
            (pl.col("h") >= x).alias("trig"),
            pl.when(pl.col("o") >= x).then(pl.col("o")).otherwise(x).alias("sell"),
        ).with_columns(((pl.col("sell") - pl.col("c")) * 1e4 - COST_BP).alias("ret_bp"))
        t = g.filter(pl.col("trig"))
        n = t.height
        if n < 10:
            rows.append({"label": label, "x": x, "n": n})
            continue
        rows.append({
            "label": label, "x": x, "n": n,
            "per_day": round(n / g.height, 4),
            "mean_bp": round(t["ret_bp"].mean(), 1),
            "t": round(t["ret_bp"].mean() / (t["ret_bp"].std() / (n ** 0.5)), 2),
            "sell_fly": round((t["c"] > t["sell"]).mean() * 100, 1),
            "avg_extra_up": round((t["c"] - t["sell"]).mean() * 1e4, 1),
            "close_above_x": round((t["c"] >= x).mean() * 100, 1),
            "gap_open_share": round((t["o"] >= x).mean() * 100, 1),
        })
    return pl.DataFrame(rows)


def main() -> None:
    df = load()
    print("样本", df.height, df["symbol"].n_unique(), df["date"].min(), df["date"].max())

    print("\n=== 近两年（2024-01-01~2026-12-11） ===")
    r = stat(df.filter(pl.col("date") >= date(2024, 1, 1)), "2024-2026")
    print(r.select([c for c in r.columns if c in
                    ("x", "n", "per_day", "mean_bp", "t", "sell_fly", "avg_extra_up", "close_above_x", "gap_open_share")]))
    r.write_parquet("data/.scratch/etf_tp/high_thresh.parquet")

    print("\n=== 分年 每笔 bp（n 在括号内） ===")
    for y in (2024, 2025, 2026):
        s = df.filter((pl.col("date") >= date(y, 1, 1)) & (pl.col("date") <= date(y, 12, 31)))
        rows = []
        for x in THRESH:
            g = s.with_columns(
                (pl.col("h") >= x).alias("trig"),
                pl.when(pl.col("o") >= x).then(pl.col("o")).otherwise(x).alias("sell"),
            ).with_columns(((pl.col("sell") - pl.col("c")) * 1e4 - COST_BP).alias("ret_bp"))
            t = g.filter(pl.col("trig"))
            rows.append(f"{x*100:.0f}%:{t['ret_bp'].mean():+.0f}bp({t.height})" if t.height else f"{x*100:.0f}%:-")
        print(y, " | ".join(rows))

    print("\n=== 512400 近两年 ===")
    one = df.filter((pl.col("symbol") == "512400.SH") & (pl.col("date") >= date(2024, 1, 1)))
    rows = []
    for x in THRESH:
        g = one.with_columns(
            (pl.col("h") >= x).alias("trig"),
            pl.when(pl.col("o") >= x).then(pl.col("o")).otherwise(x).alias("sell"),
        ).with_columns(((pl.col("sell") - pl.col("c")) * 1e4 - COST_BP).alias("ret_bp"))
        t = g.filter(pl.col("trig"))
        if t.height >= 5:
            rows.append(f"{x*100:.0f}%: {t['ret_bp'].mean():+.0f}bp / {t.height}次 / 卖飞{(t['c']>t['sell']).mean()*100:.0f}%")
    print("\n".join(rows))


if __name__ == "__main__":
    main()
