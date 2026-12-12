"""测「触达 x% 卖出后，日内是否回落到能接回的价格」。

用 5min 路径，对每个 symbol-day：
- 首次触达 x%（相对前收）→ 卖出价 sell
- 触达之后到当日收盘，最低价 min_low 相对 sell 的回落幅度 drop = (sell - min_low)/sell
- 若能回落到 y%，则按 y% 接回，锁定 (x - y) 的价差
- 不能接回：分别按「收盘接回」与「不接回」两种处置
这是「有条件回买」的倒T，与「无条件收盘买回」是两回事。
"""
from __future__ import annotations

import polars as pl

P = "data/etf_5min_sina/etf_5min.parquet"
XS = [0.005, 0.008, 0.010, 0.015, 0.020, 0.030]
YS = [0.003, 0.005, 0.008, 0.010, 0.015]
COST_BP = 2.0


def main() -> None:
    df = pl.read_parquet(P).with_columns(pl.col("datetime").cast(pl.Datetime("us")))
    df = df.sort(["symbol", "datetime"])
    day = (
        df.group_by(["symbol", "date"])
        .agg(
            pl.col("close").sort_by("datetime").last().alias("dclose"),
            pl.len().alias("bars"),
        )
        .sort(["symbol", "date"])
        .with_columns(pl.col("dclose").shift(1).over("symbol").alias("prev_close"))
        .filter(pl.col("prev_close").is_not_null() & (pl.col("prev_close") > 0) & (pl.col("bars") >= 20))
    )
    # 流动性过滤：日均成交额 >= 5000 万（5min amount 单位=元）
    liq = (
        df.group_by(["symbol", "date"]).agg(pl.col("amount").sum().alias("amt"))
        .group_by("symbol").agg(pl.col("amt").mean().alias("avg_amt"))
        .filter(pl.col("avg_amt") >= 5e7)
    )
    print("流动性过滤后 ETF 数:", liq.height, "/", df["symbol"].n_unique())
    df = df.join(liq.select("symbol"), on="symbol")
    day = day.join(liq.select("symbol"), on="symbol")
    df = df.join(day.select(["symbol", "date", "prev_close"]), on=["symbol", "date"])
    df = df.with_columns(
        (pl.col("high") / pl.col("prev_close") - 1).alias("h_pct"),
        (pl.col("open") / pl.col("prev_close") - 1).alias("o_pct"),
        (pl.col("low") / pl.col("prev_close") - 1).alias("l_pct"),
    )

    rows = []
    for x in XS:
        hit = df.filter(pl.col("h_pct") >= x)
        first = (
            hit.group_by(["symbol", "date"])
            .agg(
                pl.col("datetime").min().alias("t_hit"),
                pl.col("o_pct").sort_by("datetime").first().alias("hit_o"),
            )
        )
        first = first.join(day.select(["symbol", "date", "prev_close", "dclose"]), on=["symbol", "date"])
        first = first.with_columns(
            pl.when(pl.col("hit_o") >= x).then(pl.col("hit_o")).otherwise(x).alias("sell_pct"),
        )
        # 触达之后（含触达那根 bar 之后）的最低价
        after = (
            df.join(first.select(["symbol", "date", "t_hit"]), on=["symbol", "date"])
            .filter(pl.col("datetime") > pl.col("t_hit"))
            .group_by(["symbol", "date"])
            .agg(pl.col("low").min().alias("post_low"))
        )
        first = first.join(after, on=["symbol", "date"])
        first = first.with_columns(
            (1 - pl.col("post_low") / pl.col("prev_close") / (1 + pl.col("sell_pct"))).alias("drop"),
            (pl.col("dclose") / pl.col("prev_close") - 1).alias("c_pct"),
        )
        n = first.height
        base = {
            "x": x, "n": n,
            "trigger_rate": round(n / day.height, 3),
        }
        for y in YS:
            ok = first.filter(pl.col("drop").fill_null(0.0) >= y)
            hit_rate = ok.height / n
            # 接回的：锁定 (x - y)；未接回的按收盘接回，收益 = x - c_pct
            ret_back = pl.concat([
                # 卖在 sell，买在 sell-y，价差就是 y（以昨收为基准的收益率）
                ok.with_columns(pl.lit(y).alias("r")).select("r"),
                first.filter(pl.col("drop").fill_null(0.0) < y)
                .select((pl.col("sell_pct") - pl.col("c_pct")).alias("r")),
            ])
            assert ret_back.height == n, (ret_back.height, n)
            ret_all = (ret_back["r"] * 1e4 - COST_BP)
            base[f"y{y*100:.1f}"] = f"{hit_rate*100:.0f}%|{ret_all.mean():.1f}bp"
        rows.append(base)
    print(pl.DataFrame(rows).to_pandas().to_string(index=False))
    print("\n格式：y=回落后接回的概率 | 平均每笔 bp（含未接回按收盘接回，扣2bp）")


if __name__ == "__main__":
    main()
