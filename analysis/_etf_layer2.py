"""修正抽样：按共同交易日每 20 日取一次，保住同日全截面。

上一版 `_etf_layer_decomp.py` 按「每只 ETF 自己的第 20/40/60…根」取样，
结果每个交易日只剩约 1/20 的标的、每个主题不足 3 只，主题层直接塌掉。
截面研究必须按日历取样：所有标的都取同一批日期。

本脚本给三个数（全部相对同日截面均值，按月中位聚合后给 t）：
  A. 主题层：主题动量（60 日）分档 → 主题未来 20/60 日超额；
  B. 主题内：同主题「距低点最近 vs 最远」的未来 20 日超额差；
  C. 主题内理论上限：同主题当日最强 vs 最弱的未来 20 日超额差（完美选品的上限）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analysis"))
from etf_lifecycle import theme_of  # noqa: E402

OUT = ROOT / "data" / ".scratch" / "regime_falsify" / "etf_layer2.json"
STEP = 20
FWD = 20


def load() -> pl.DataFrame:
    meta = pl.read_parquet(ROOT / "data" / "instruments_etf" / "instruments_etf.parquet")
    meta = meta.with_columns(
        pl.col("name").map_elements(theme_of, return_dtype=pl.Utf8).alias("theme"))
    df = pl.read_parquet(ROOT / "data" / "etf_lifecycle" / "daily.parquet")
    df = df.filter(pl.col("close") > 0).sort(["symbol", "date"])
    cnt = df.group_by("symbol").agg(pl.len().alias("n")).filter(pl.col("n") >= 500)
    df = df.join(cnt.select("symbol"), on="symbol").join(
        meta.select(["symbol", "theme"]), on="symbol", how="inner")
    df = df.with_columns([
        pl.col("close").shift(60).over("symbol").alias("c60"),
        pl.col("close").shift(-FWD).over("symbol").alias("cf"),
        pl.col("close").rolling_min(250, min_samples=250).over("symbol").alias("lo250"),
    ])
    df = df.with_columns([
        (pl.col("close") / pl.col("c60") - 1).alias("mom"),
        (pl.col("cf") / pl.col("close") - 1).alias("fwd"),
        (pl.col("close") / pl.col("lo250") - 1).alias("rev"),
    ]).drop_nulls(["mom", "fwd", "rev"])
    df = df.filter(pl.col("date") >= "2016-01-01")
    # 按共同交易日取样：日期去重排序后每 STEP 个取一个
    dates = df["date"].unique().sort()
    keep = dates.gather_every(STEP)
    return df.filter(pl.col("date").is_in(keep))


def tstat(x: np.ndarray) -> tuple[float, float, int]:
    x = x[np.isfinite(x)]
    if len(x) < 4:
        return (float("nan"), float("nan"), len(x))
    return (float(x.mean()) * 1e4, float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x)))), len(x))


def monthly(df: pl.DataFrame, col: str) -> tuple[float, float, int]:
    m = (df.with_columns(pl.col("date").str.slice(0, 7).alias("m"))
         .group_by("m").agg(pl.col(col).mean()).sort("m")[col].to_numpy())
    return tstat(m)


def main() -> None:
    df = load()
    n_dates = df["date"].n_unique()
    print(f"取样后 {n_dates} 个共同交易日，{df['symbol'].n_unique()} 只 ETF，"
          f"{df['theme'].n_unique()} 个主题，每日期中位标的数 "
          f"{df.group_by('date').len()['len'].median():.0f}")

    df = df.with_columns((pl.col("fwd") - pl.col("fwd").mean().over("date")).alias("ex"))

    # A. 主题层
    th = (df.group_by(["date", "theme"]).agg(
        pl.col("mom").mean().alias("t_mom"), pl.col("ex").mean().alias("t_ex"), pl.len().alias("n"))
        .filter(pl.col("n") >= 3))
    th = th.with_columns((pl.col("t_mom") - pl.col("t_mom").mean().over("date")).alias("m_x"))
    q = th.with_columns((((pl.col("t_mom").rank("ordinal").over("date") - 1) * 3
                          / pl.col("t_mom").count().over("date")).floor().cast(pl.Int32)).alias("b"))
    out: dict = {"sample": {"dates": n_dates, "symbols": int(df["symbol"].n_unique()),
                            "themes": int(th["theme"].n_unique())}}
    print("\nA. 主题动量分档 → 主题未来 20 日超额（bp）")
    out["theme_buckets"] = []
    for k in range(3):
        sub = q.filter(pl.col("b") == k)
        bp, t, m = monthly(sub, "t_ex")
        out["theme_buckets"].append({"bin": k, "bp": round(bp, 1), "t": round(t, 2), "months": m,
                                     "n": int(sub.height)})
        print(f"  Q{k}  {bp:+7.1f}bp  t={t:+.2f}  月={m}")

    # B. 主题内：距低点最近 vs 最远
    dd = df.with_columns([
        pl.col("rev").rank("ordinal").over(["date", "theme"]).alias("rk"),
        pl.col("rev").count().over(["date", "theme"]).alias("cn"),
        pl.col("ex").rank("ordinal").over(["date", "theme"]).alias("ek"),
    ]).filter(pl.col("cn") >= 3)
    print("\nB. 同主题内选品（未来 20 日超额，bp）")
    out["intra"] = {}
    for label, cond in (("距低点最近", pl.col("rk") == 1),
                        ("距低点最远", pl.col("rk") == pl.col("cn")),
                        ("当日最强(上限)", pl.col("ek") == pl.col("cn")),
                        ("当日最弱(下限)", pl.col("ek") == 1)):
        sub = dd.filter(cond)
        bp, t, m = monthly(sub, "ex")
        out["intra"][label] = {"bp": round(bp, 1), "t": round(t, 2), "months": m, "n": int(sub.height)}
        print(f"  {label:<14} {bp:+7.1f}bp  t={t:+.2f}  月={m}  笔={sub.height}")

    spread = out["intra"]["当日最强(上限)"]["bp"] - out["intra"]["当日最弱(下限)"]["bp"]
    out["intra_spread_bp"] = round(spread, 1)
    print(f"\nC. 主题内完美选品上下限差 = {spread:+.1f}bp / 20 日")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
