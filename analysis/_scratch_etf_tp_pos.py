"""补充：
C) 以开盘价为成本的「正T」口径（开盘买 → 涨 x% 卖 → 收盘清仓），对照倒T；
D) 512400 单独：近两年与全历史，含 sigma 水平；
E) 完整季度序列打印。
"""
from __future__ import annotations

import glob
from datetime import date
from pathlib import Path

import polars as pl

DAILY = Path("data/.scratch/etf_tp/daily")
GRID = [0.003, 0.005, 0.008, 0.010, 0.015, 0.020, 0.030]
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
        (pl.col("close") / pl.col("prev_close") - 1).alias("close_pct"),
        (pl.col("close") / pl.col("open") - 1).alias("oc_pct"),
    )
    return df.filter(~((pl.col("open_pct") < -0.015) & (pl.col("high_pct") < -0.010)))


def positive_t(df: pl.DataFrame, label: str) -> pl.DataFrame:
    """开盘买入，日内相对开盘涨幅 >= x 则卖出，否则收盘卖出。"""
    rows = []
    for x in GRID:
        g = df.with_columns(
            (pl.col("high_pct") - pl.col("open_pct")).alias("intra_high"),
            ((pl.col("high_pct") - pl.col("open_pct")) >= x).alias("trig"),
        ).with_columns(
            pl.when(pl.col("trig")).then(x).otherwise(pl.col("oc_pct")).alias("ret_gross"),
        ).with_columns((pl.col("ret_gross") * 1e4 - COST_BP).alias("ret_bp"))
        n = g.height
        rows.append(
            {
                "label": label, "x": x,
                "trig_rate": round(g["trig"].mean(), 3),
                "mean_bp": round(g["ret_bp"].mean(), 2),
                "t": round(g["ret_bp"].mean() / (g["ret_bp"].std() / (n ** 0.5)), 2),
                "win": round((g["ret_bp"] > 0).mean() * 100, 1),
            }
        )
    return pl.DataFrame(rows)


def main() -> None:
    df = load()
    recent = df.filter(pl.col("date") >= date(2024, 1, 1))
    print("=== 正T（开盘买→涨x%卖→收盘清）近两年 ===")
    print(positive_t(recent, "positive_t_2024_2026"))

    print("\n=== 正T 全历史 ===")
    print(positive_t(df, "positive_t_all"))

    # 512400
    one = df.filter(pl.col("symbol") == "512400.SH")
    r2 = one.filter(pl.col("date") >= date(2024, 1, 1))
    print(f"\n=== 512400 近两年 daily sigma 中位 = {one.filter(pl.col('date')>=date(2024,1,1))['close_pct'].std()*100:.2f}% ===")
    print("近两年动：", r2.select(pl.col("close_pct").std().alias("sigma")),
          "日均振幅 high-low:", round(r2.select((pl.col("high_pct")-pl.col("low_pct")).mean()).item()*100, 2), "%")

    print("\n=== 512400 分年 倒T（x 固定） ===")
    for y in (2022, 2023, 2024, 2025, 2026):
        sub = one.filter((pl.col("date") >= date(y, 1, 1)) & (pl.col("date") <= date(y, 12, 31)))
        out = []
        for x in GRID:
            g = sub.with_columns(
                (pl.col("high_pct") >= x).alias("trig"),
                pl.when(pl.col("open_pct") >= x).then(pl.col("open_pct")).otherwise(x).alias("sell_pct"),
            ).with_columns(((pl.col("sell_pct") - pl.col("close_pct")) * 1e4 - COST_BP).alias("ret_bp"))
            t = g.filter(pl.col("trig"))
            out.append(f"x={x*100:.1f}%: n={t.height} bp={t['ret_bp'].mean():.1f}")
        print(y, " | ".join(out))

    # 完整季度
    g = df.filter(pl.col("date") >= date(2021, 1, 1)).with_columns(
        (pl.col("high_pct") >= 0.010).alias("trig"),
        pl.when(pl.col("open_pct") >= 0.010).then(pl.col("open_pct")).otherwise(0.010).alias("sell_pct"),
        pl.col("date").dt.strftime("%YQ%q").alias("q"),
    ).filter(pl.col("trig")).with_columns(((pl.col("close_pct") - pl.col("sell_pct")) * 1e4).alias("drift_bp"))
    q = g.group_by("q").agg(
        pl.len().alias("n"), pl.col("drift_bp").mean().round(1).alias("drift_bp"),
        (pl.col("close_pct") > pl.col("sell_pct")).mean().round(3).alias("sell_fly"),
    ).sort("q")
    print("\n=== x=1% 触达后漂移 全季度 ===")
    print(q.to_pandas().to_string(index=False))


if __name__ == "__main__":
    main()
