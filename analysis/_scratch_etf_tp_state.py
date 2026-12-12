"""按市场生命周期五态（上证 000001.SH，逐日因果重放）切分 ETF 日内卖出表现。

状态来自 market_lifecycle.Lifecycle.points（confirmed_index 重放，无前视），
按 date 映射到每只 ETF 的每个交易日。

对比口径：日内最高涨幅 >= x 时卖在 x，基准是当日收盘，扣 2bp。
"""
from __future__ import annotations

import glob
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, "backend")

import polars as pl  # noqa: E402

from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle, _load  # noqa: E402

DAILY = Path("data/.scratch/etf_tp/daily")
THRESH = [0.02, 0.03, 0.04, 0.05, 0.06]
COST_BP = 2.0
LABEL = {"uptrend": "上行", "top_forming": "顶部形成", "downtrend": "下行",
         "bottom_forming": "底部形成", "range": "区间"}


def state_map(symbol: str = "000001.SH") -> pl.DataFrame:
    fr = _load(Path("data"), symbol)
    lc = Lifecycle(symbol, fr, DEFAULT_THRESHOLD, with_stats=False)
    return pl.DataFrame({
        "date": [d for d in lc.dates],
        "state": [p.state for p in lc.points],
    }).with_columns(pl.col("date").str.to_date("%Y-%m-%d"))


def load_etf() -> pl.DataFrame:
    files = sorted(glob.glob(str(DAILY / "*.parquet")))
    df = pl.concat([pl.read_parquet(f) for f in files], how="vertical")
    df = df.with_columns(pl.col("date").str.to_date("%Y-%m-%d")).sort(["symbol", "date"])
    df = df.with_columns(pl.col("close").shift(1).over("symbol").alias("pc"))
    df = df.filter(pl.col("pc").is_not_null() & (pl.col("pc") > 0) & (pl.col("volume") > 0))
    df = df.with_columns(
        (pl.col("open") / pl.col("pc") - 1).alias("o"),
        (pl.col("high") / pl.col("pc") - 1).alias("h"),
        (pl.col("close") / pl.col("pc") - 1).alias("c"),
    )
    return df.filter(~((pl.col("o") < -0.015) & (pl.col("h") < -0.010)))


def stat(df: pl.DataFrame, label: str) -> pl.DataFrame:
    rows = []
    for x in THRESH:
        g = df.with_columns(
            (pl.col("h") >= x).alias("trig"),
            pl.when(pl.col("o") >= x).then(pl.col("o")).otherwise(x).alias("sell"),
        ).with_columns(((pl.col("sell") - pl.col("c")) * 1e4 - COST_BP).alias("r"))
        t = g.filter(pl.col("trig"))
        if t.height < 15:
            rows.append({"seg": label, "x": x, "n": t.height, "bp": None, "t": None, "fly": None})
            continue
        rows.append({
            "seg": label, "x": x, "n": t.height,
            "bp": round(t["r"].mean(), 1),
            "t": round(t["r"].mean() / (t["r"].std() / (t.height ** 0.5)), 2),
            "fly": round((t["c"] > t["sell"]).mean() * 100, 1),
        })
    return pl.DataFrame(rows)


def main() -> None:
    sm = state_map()
    df = load_etf().join(sm, on="date", how="inner")
    print("对齐后", df.height, "只日；状态覆盖", df["state"].n_unique())
    print("当前状态:", sm["state"][-1], "| 自", sm.filter(pl.col("state") != sm["state"][-1])["date"].max())

    recent = df.filter(pl.col("date") >= date(2024, 1, 1))
    print("\n=== 近两年：按五态分组 ===")
    out = []
    for st in ["uptrend", "top_forming", "bottom_forming", "downtrend", "range"]:
        s = recent.filter(pl.col("state") == st)
        if s.height:
            out.append(stat(s, LABEL[st]))
    res = pl.concat(out)
    print(res.to_pandas().to_string(index=False))
    res.write_parquet("data/.scratch/etf_tp/by_state.parquet")

    print("\n=== 全历史（2017~2026）按五态 ===")
    out = []
    for st in ["uptrend", "top_forming", "bottom_forming", "downtrend", "range"]:
        s = df.filter(pl.col("state") == st)
        if s.height:
            out.append(stat(s, LABEL[st]))
    print(pl.concat(out).to_pandas().to_string(index=False))

    print("\n=== 当前这一段（2026-07-17 起，100 天） ===")
    cur = df.filter(pl.col("date") >= date(2026, 7, 17))
    print(stat(cur, "当前段").to_pandas().to_string(index=False))


if __name__ == "__main__":
    main()
