"""低价股因子检验（候选 2，hotmoney-stock-picking.md）。

市场流传：游资偏好低价股（5-15 元，妖股启动常在 10 元内），低价股翻倍心理门槛低、
散户跟风意愿强。检验：低价股是否有超额。

关键陷阱（stock-dip-repair 已记录）：
  - 前复权价 close 跨年不可比（复权基准漂移），绝对价位不可比。
  - 所以「低价」用 raw_close（原始名义价，散户实际看到的价格）分档。
  - 收益用 close（前复权）算，跨除权成立。
  - 低价股 ≈ 小市值，必须控制市值分离两个效应。

检验：
  A 绝对分档：raw_close 阈值分档 → fwd20 超额（去全市场等权）
  B 横截面分位：当日 raw_close 分位（最低 20% vs 最高 20%）
  C 控制市值：市值 3 层 × 价格 2 组（低价 vs 高价）
  D 两段样本外：2013-2018 vs 2019-2026
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "analysis/_diag_low_price_result.json"
EPS = 1e-12


def load() -> pl.DataFrame:
    files = sorted(Path(ROOT, "data/kline_daily_enriched").glob("date=*/part.parquet"))
    files = [f for f in files if f.parent.name.split("date=")[1] >= "2012-01-01"]
    parts = []
    for f in files:
        parts.append(pl.read_parquet(f).select(
            ["symbol", "date", "raw_close", "close", "amount", "turnover_rate"]))
    df = pl.concat(parts).sort(["symbol", "date"])
    c = pl.col("close")
    df = df.with_columns([
        (c.shift(-21).over("symbol") / c.shift(-1).over("symbol") - 1).alias("fwd20"),
        (c.shift(-6).over("symbol") / c.shift(-1).over("symbol") - 1).alias("fwd5"),
    ])
    # 市值（流通市值 20 日中位，amount/换手反推）
    fcap = pl.col("amount") / (pl.col("turnover_rate") / 100 + EPS)
    df = df.with_columns(fcap.rolling_median(20, min_samples=10).over("symbol").alias("fcap20"))
    for h in (5, 20):
        mkt = df.group_by("date").agg(pl.col(f"fwd{h}").mean().alias(f"mkt{h}"))
        df = df.join(mkt, on="date", how="left").with_columns(
            (pl.col(f"fwd{h}") - pl.col(f"mkt{h}")).alias(f"exc{h}"))
    return df


def _ttest(x: pl.Series) -> float:
    v = x.drop_nulls().to_numpy()
    if len(v) < 3:
        return float("nan")
    m, sd = v.mean(), v.std(ddof=1)
    return round(m / (sd / len(v) ** 0.5), 3) if sd > 0 else float("nan")


def _price_bucket(df: pl.DataFrame) -> pl.DataFrame:
    """raw_close 绝对分档（游资口径）。"""
    rc = pl.col("raw_close")
    return df.with_columns(
        pl.when(rc < 2).then(0)
        .when(rc < 3).then(1)
        .when(rc < 5).then(2)
        .when(rc < 10).then(3)
        .when(rc < 15).then(4)
        .when(rc < 20).then(5)
        .when(rc < 50).then(6)
        .otherwise(7).alias("pbucket")
    )


def _monthly_series(df: pl.DataFrame, col: str) -> tuple[pl.Series, pl.Series]:
    """按月聚簇：每月一个分档均值，返回（月序列，分档均值序列）。"""
    pass


def main() -> int:
    t0 = time.time()
    df = load()
    df = _price_bucket(df)
    labels = {0: "<2元", 1: "2-3元", 2: "3-5元", 3: "5-10元", 4: "10-15元",
              5: "15-20元", 6: "20-50元", 7: ">50元"}
    result: dict = {"A_absolute_bucket": {}, "B_cross_sectional": {}, "C_control_mcap": {},
                    "D_by_period": {}}

    # A 绝对分档（池化）
    for b in range(8):
        sub = df.filter(pl.col("pbucket") == b)
        e5 = sub["exc5"].drop_nulls()
        e20 = sub["exc20"].drop_nulls()
        result["A_absolute_bucket"][labels[b]] = {
            "n": sub.height,
            "n_symbols": sub["symbol"].n_unique(),
            "fwd5_bp": round(e5.mean() * 1e4, 1),
            "fwd20_bp": round(e20.mean() * 1e4, 1),
        }

    # A 的按月聚簇（5-15元 游资区间 vs 全市场其他）
    target = df.filter(pl.col("pbucket").is_in([3, 4]))
    other = df.filter(~pl.col("pbucket").is_in([3, 4]))
    result["A_monthly"] = _diff_monthly(target, other, "exc20", "low5_15_vs_other")

    # B 横截面分位：当日 raw_close 分位，最低 20% vs 最高 20%
    df = df.with_columns(
        (pl.col("raw_close").rank("average").over("date") / pl.len().over("date")).alias("p_price"))
    low = df.filter(pl.col("p_price") <= 0.2)
    high = df.filter(pl.col("p_price") >= 0.8)
    for tag, sub in (("low20", low), ("high20", high)):
        result["B_cross_sectional"][tag] = {
            "n": sub.height, "fwd20_bp": round(sub["exc20"].drop_nulls().mean() * 1e4, 1)}
    result["B_cross_sectional"]["diff_low_high"] = round(
        (low["exc20"].drop_nulls().mean() - high["exc20"].drop_nulls().mean()) * 1e4, 1)
    result["B_monthly"] = _diff_monthly(low, high, "exc20", "low20_vs_high20")

    # C 控制市值：市值 3 层 × 价格 2 组（低价 <5 元 vs 高价 >20 元）
    df = df.with_columns(
        (pl.col("fcap20").rank("average").over("date") / pl.len().over("date") * 3)
        .floor().clip(0, 2).cast(pl.Int32).alias("cap_t"))
    cheap = df.filter(pl.col("raw_close") < 5)
    dear = df.filter(pl.col("raw_close") > 20)
    for cap in (0, 1, 2):
        a = cheap.filter(pl.col("cap_t") == cap)["exc20"].drop_nulls()
        b = dear.filter(pl.col("cap_t") == cap)["exc20"].drop_nulls()
        result["C_control_mcap"][f"cap{cap}"] = {
            "cheap_bp": round(a.mean() * 1e4, 1), "cheap_n": a.len(),
            "dear_bp": round(b.mean() * 1e4, 1), "dear_n": b.len(),
            "diff_bp": round((a.mean() - b.mean()) * 1e4, 1),
        }

    # D 两段样本外：2013-2018 vs 2019-2026
    df = df.with_columns(pl.col("date").dt.year().alias("yr"))
    for tag, lo, hi in (("2013-18", 2013, 2018), ("2019-26", 2019, 2026)):
        sub = df.filter((pl.col("yr") >= lo) & (pl.col("yr") <= hi))
        for b in (0, 1, 2, 3, 4, 5, 6, 7):
            s = sub.filter(pl.col("pbucket") == b)
            result["D_by_period"].setdefault(labels[b], {})[tag] = round(
                s["exc20"].drop_nulls().mean() * 1e4, 1)

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"\n{time.time()-t0:.1f}s -> {OUT}")
    return 0


def _diff_monthly(a: pl.DataFrame, b: pl.DataFrame, col: str, tag: str) -> dict:
    """按月聚簇：a 组每月均值 - b 组每月均值，返回 diff 序列的统计。"""
    a = a.with_columns(pl.col("date").dt.truncate("1mo").alias("mo"))
    b = b.with_columns(pl.col("date").dt.truncate("1mo").alias("mo"))
    am = a.group_by("mo").agg([pl.col(col).mean().alias("a"), pl.len().alias("na")])
    bm = b.group_by("mo").agg([pl.col(col).mean().alias("b"), pl.len().alias("nb")])
    j = am.join(bm, on="mo", how="inner").filter(
        (pl.col("na") >= 10) & (pl.col("nb") >= 10)).with_columns(
        (pl.col("a") - pl.col("b")).alias("diff")).sort("mo")
    if j.height >= 3:
        v = j["diff"].drop_nulls().drop_nans().to_numpy()
        if len(v) >= 3:
            return {"n_months": len(v), "mean_bp": round(v.mean() * 1e4, 1),
                    "t": round(v.mean() / (v.std(ddof=1) / len(v) ** 0.5), 3) if v.std(ddof=1) > 0 else None,
                    "n_pos": int((v > 0).sum())}
    return {"n_months": j.height}


if __name__ == "__main__":
    sys.exit(main())
