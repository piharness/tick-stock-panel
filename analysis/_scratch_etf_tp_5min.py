"""用 5min 真实路径校验「日内涨幅触达 → 收盘买回」的倒T 收益。

相对日K 的关键差异：能看到首次触达的时刻，因此可以区分
「触达后继续涨（动量延续）」与「收盘自然贴近 high（日K 前视）」。
"""
from __future__ import annotations

import polars as pl

P = "data/etf_5min_sina/etf_5min.parquet"
GRID = [0.003, 0.005, 0.008, 0.010, 0.012, 0.015, 0.020, 0.025, 0.030]
OUT = "data/.scratch/etf_tp/five_min.parquet"


def main() -> None:
    df = pl.read_parquet(P).with_columns(pl.col("datetime").cast(pl.Datetime("us")))
    df = df.sort(["symbol", "datetime"])

    # 每个 symbol-date 的日末收盘与前收
    day = (
        df.group_by(["symbol", "date"])
        .agg(
            pl.col("close").sort_by("datetime").last().alias("dclose"),
            pl.col("open").sort_by("datetime").first().alias("dopen"),
            pl.col("datetime").min().alias("t0"),
            pl.col("datetime").max().alias("t_end"),
            pl.len().alias("bars"),
        )
        .sort(["symbol", "date"])
        .with_columns(pl.col("dclose").shift(1).over("symbol").alias("prev_close"))
        .filter(pl.col("prev_close").is_not_null() & (pl.col("prev_close") > 0))
    )
    df = df.join(day.select(["symbol", "date", "prev_close", "dclose", "bars"]), on=["symbol", "date"])
    df = df.filter(pl.col("bars") >= 20)  # 当日 5min bar 不足的剔除（半日/停牌）

    df = df.with_columns(
        (pl.col("open") / pl.col("prev_close") - 1).alias("o_pct"),
        (pl.col("high") / pl.col("prev_close") - 1).alias("h_pct"),
        (pl.col("close") / pl.col("prev_close") - 1).alias("c_pct"),
        (pl.col("datetime").dt.strftime("%H:%M").cast(pl.Utf8)).alias("hhmm"),
    )

    rows = []
    for x in GRID:
        hit = df.filter(pl.col("h_pct") >= x)
        if hit.height == 0:
            continue
        first = (
            hit.group_by(["symbol", "date"])
            .agg(
                pl.col("hhmm").sort_by("datetime").first().alias("hit_time"),
                pl.col("o_pct").sort_by("datetime").first().alias("hit_o"),
                pl.col("dclose").first().alias("dclose"),
                pl.col("prev_close").first().alias("prev_close"),
            )
        )
        # 成交价：若触达 bar 的开盘已超阈值，按开盘；否则按阈值价
        first = first.with_columns(
            pl.when(pl.col("hit_o") >= x).then(pl.col("hit_o")).otherwise(x).alias("sell_pct"),
        ).with_columns(
            pl.col("dclose").truediv(pl.col("prev_close")).sub(1).alias("c_pct"),
        ).with_columns(
            ((pl.col("sell_pct") - pl.col("c_pct")) * 1e4 - 2.0).alias("ret_bp"),
            (pl.col("hit_time").str.slice(0, 2).cast(pl.Int32)).alias("hour"),
        )
        n = first.height
        rows.append(
            {
                "x": x,
                "n": n,
                "trigger_rate": round(n / day.height, 3),
                "mean_bp": round(first["ret_bp"].mean(), 2),
                "t": round(first["ret_bp"].mean() / (first["ret_bp"].std() / (n ** 0.5)), 2),
                "win_rate": round((first["ret_bp"] > 0).mean() * 100, 1),
                "sell_fly_rate": round((first["c_pct"] > first["sell_pct"]).mean() * 100, 1),
                "hit_before_10": round((first["hour"] < 10).mean() * 100, 1),
                "hit_after_14": round((first["hour"] >= 14).mean() * 100, 1),
            }
        )
        if x == 0.010:
            first.write_parquet(OUT)

    res = pl.DataFrame(rows)
    res.write_parquet("data/.scratch/etf_tp/five_min_stats.parquet")
    print("样本 symbol-day:", day.height, "ETF:", day["symbol"].n_unique(),
          "日期:", day["date"].min(), "~", day["date"].max())
    print(res)


if __name__ == "__main__":
    main()
