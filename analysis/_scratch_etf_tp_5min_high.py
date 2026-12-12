"""高阈值触达后的日内路径（5min）：涨到 2/3/4/5/6% 之后，收盘前是继续冲还是回落。

输出每个阈值：
- 首次触达时刻分布（中位、10 点前占比）
- 触达后最大续涨 / 最大回撤（相对卖点，bp）
- 收盘高于卖点占比、收盘涨幅中位
- 触达后回落到 sell-y 的概率（y=0.5%/1.0%/2.0%）—— 决定「高抛低吸」有没有机会
"""
from __future__ import annotations

import polars as pl

P = "data/etf_5min_sina/etf_5min.parquet"
THRESH = [0.02, 0.03, 0.04, 0.05, 0.06]
DROPS = [0.005, 0.010, 0.020]


def main() -> None:
    df = pl.read_parquet(P).with_columns(pl.col("datetime").cast(pl.Datetime("us")))
    df = df.sort(["symbol", "datetime"])

    liq = (
        df.group_by(["symbol", "date"]).agg(pl.col("amount").sum().alias("amt"))
        .group_by("symbol").agg(pl.col("amt").mean().alias("avg_amt"))
        .filter(pl.col("avg_amt") >= 5e7)
    )
    df = df.join(liq.select("symbol"), on="symbol")
    print("流动性过滤后 ETF:", liq.height)

    day = (
        df.group_by(["symbol", "date"])
        .agg(pl.col("close").sort_by("datetime").last().alias("dclose"), pl.len().alias("bars"))
        .sort(["symbol", "date"])
        .with_columns(pl.col("dclose").shift(1).over("symbol").alias("pc"))
        .filter(pl.col("pc").is_not_null() & (pl.col("bars") >= 20))
    )
    df = df.join(day.select(["symbol", "date", "pc"]), on=["symbol", "date"])
    df = df.with_columns(
        (pl.col("high") / pl.col("pc") - 1).alias("h"),
        (pl.col("open") / pl.col("pc") - 1).alias("o"),
        (pl.col("low") / pl.col("pc") - 1).alias("l"),
        pl.col("datetime").dt.strftime("%H:%M").alias("hm"),
    )

    rows = []
    for x in THRESH:
        hit = df.filter(pl.col("h") >= x)
        first = (
            hit.group_by(["symbol", "date"])
            .agg(
                pl.col("datetime").min().alias("t_hit"),
                pl.col("o").sort_by("datetime").first().alias("hit_o"),
                pl.col("hm").sort_by("datetime").first().alias("hit_hm"),
            )
            .join(day.select(["symbol", "date", "pc", "dclose"]), on=["symbol", "date"])
            .with_columns(pl.when(pl.col("hit_o") >= x).then(pl.col("hit_o")).otherwise(x).alias("sell"))
        )
        after = (
            df.join(first.select(["symbol", "date", "t_hit"]), on=["symbol", "date"])
            .filter(pl.col("datetime") > pl.col("t_hit"))
            .group_by(["symbol", "date"])
            .agg(pl.col("high").max().alias("post_high"), pl.col("low").min().alias("post_low"))
        )
        first = first.join(after, on=["symbol", "date"], how="left")
        first = first.with_columns(
            (pl.col("dclose") / pl.col("pc") - 1).alias("c"),
            (pl.col("post_high") / pl.col("pc") - 1).alias("ph"),
            (pl.col("post_low") / pl.col("pc") - 1).alias("pl"),
            pl.col("hit_hm").str.slice(0, 2).cast(pl.Int32).alias("hour"),
        )
        row = {
            "x": x, "n": first.height,
            "hit_median_time": first["hit_hm"].sort().gather(first.height // 2)[0] if first.height else "-",
            "hit_before_10": round((first["hour"] < 10).mean() * 100, 1),
            "before_1330": round((first["hour"] < 13).mean() * 100, 1),
            "extra_up_bp": round((first["ph"] - first["sell"]).mean() * 1e4, 1),
            "drawdown_bp": round((first["sell"] - first["pl"]).mean() * 1e4, 1),
            "close_vs_sell_bp": round((first["c"] - first["sell"]).mean() * 1e4, 1),
            "close_above_sell": round((first["c"] > first["sell"]).mean() * 100, 1),
        }
        for d in DROPS:
            ok = first.filter((pl.col("sell") - pl.col("pl")) >= d)
            row[f"drop_{d*100:.1f}pct"] = round(ok.height / first.height * 100, 1)
        rows.append(row)

    print(pl.DataFrame(rows).to_pandas().to_string(index=False))


if __name__ == "__main__":
    main()
