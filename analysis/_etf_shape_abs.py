"""距低点 → 未来超额收益：用**绝对档位**（页面能显示的横轴），而不是分位箱。

为什么要重做：上一版按当日截面分位切箱，箱的 min/max 在每个日期各切一刀，跨日汇总后
所有箱都覆盖 [0%, +1200%]，标签无意义；且 rev 用原始比值被极端值带偏。

这一版：
- rev = log(close / 250日最低) → 档位是绝对百分比，页面上能直接写「距低点 5%~10%」；
- 收益 = 未来 20/60 日收益 − 同日全 ETF 均值（剥 β）；
- 非重叠（每只 ETF 每 20 日取 1 个）+ 按月聚合后给 t；
- 只取 2016 起（此前 ETF 数量 < 100，截面均值不可靠），并给出每年的 ETF 数。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DAILY = ROOT / "data" / "etf_lifecycle" / "daily.parquet"
OUT = ROOT / "data" / ".scratch" / "regime_falsify"

EDGES = [0.0, 0.03, 0.06, 0.10, 0.20, 0.40, 10.0]


def build(fwd: int) -> pl.DataFrame:
    df = pl.read_parquet(DAILY).filter(pl.col("close") > 0).sort(["symbol", "date"])
    cnt = df.group_by("symbol").agg(pl.len().alias("n")).filter(pl.col("n") >= 500)
    df = df.join(cnt.select("symbol"), on="symbol", how="inner")
    df = df.with_columns([
        pl.col("close").rolling_min(250, min_samples=250).over("symbol").alias("lo250"),
        pl.col("close").shift(60).over("symbol").alias("c60"),
        pl.col("close").shift(-fwd).over("symbol").alias("cf"),
    ])
    df = df.with_columns([
        (pl.col("close") / pl.col("lo250")).log().alias("rev_l"),
        (pl.col("close") / pl.col("c60") - 1).alias("mom"),
        (pl.col("cf") / pl.col("close") - 1).alias("fwd"),
    ])
    df = df.with_columns(pl.int_range(pl.len()).over("symbol").alias("i"))
    df = df.filter((pl.col("i") % 20 == 0) & (pl.col("date") >= "2016-01-01"))
    df = df.drop_nulls(["rev_l", "mom", "fwd"])
    df = df.with_columns((pl.col("fwd") - pl.col("fwd").mean().over("date")).alias("fwd_x"))
    # 主题内去均值：剔除「贴低点的 ETF 恰好扎堆在某几个主题」这个混淆
    meta = pl.read_parquet(ROOT / "data" / "instruments_etf" / "instruments_etf.parquet")
    import sys
    sys.path.insert(0, str(ROOT / "analysis"))
    from etf_lifecycle import theme_of
    meta = meta.with_columns(
        pl.col("name").map_elements(theme_of, return_dtype=pl.Utf8).alias("theme"))
    df = df.join(meta.select(["symbol", "theme"]), on="symbol", how="left")
    df = df.with_columns(
        (pl.col("fwd") - pl.col("fwd").mean().over(["date", "theme"])).alias("fwd_x_theme"))
    return df


def stat(sub: pl.DataFrame) -> dict:
    if sub.height < 200:
        return {"n": int(sub.height), "bp": None, "t": None, "months": 0}
    col = "fwd_x_theme" if "fwd_x_theme" in sub.columns else "fwd_x"
    m = (sub.with_columns(pl.col("date").str.slice(0, 7).alias("m"))
         .group_by("m").agg(pl.col(col).mean()).sort("m")[col].to_numpy())
    if len(m) < 4:
        return {"n": int(sub.height), "bp": None, "t": None, "months": len(m)}
    return {"n": int(sub.height), "bp": round(float(m.mean()) * 1e4, 1),
            "t": round(float(m.mean() / (m.std(ddof=1) / np.sqrt(len(m)))), 2),
            "months": int(len(m))}


def bucket_rev(df: pl.DataFrame) -> list[dict]:
    d = df.with_columns((pl.col("rev_l").exp() - 1).alias("rev"))
    rows = []
    for a, b in zip(EDGES[:-1], EDGES[1:]):
        sub = d.filter((pl.col("rev") >= a) & (pl.col("rev") < b))
        s = stat(sub)
        rows.append({"lo": a, "hi": b if b < 10 else None, **s})
    return rows


def cross(df: pl.DataFrame) -> list[dict]:
    """距低点（绝对档）× 60 日动量（涨/跌）的联合格。"""
    d = df.with_columns((pl.col("rev_l").exp() - 1).alias("rev"))
    rows = []
    for a, b in zip(EDGES[:-1], EDGES[1:]):
        for lab, cond in (("跌", pl.col("mom") < 0), ("涨", pl.col("mom") >= 0)):
            sub = d.filter((pl.col("rev") >= a) & (pl.col("rev") < b) & cond)
            s = stat(sub)
            rows.append({"lo": a, "hi": b if b < 10 else None, "side": lab, **s})
    return rows


def main() -> None:
    out = {}
    for h in (20, 60):
        df = build(h)
        yearly = (df.with_columns(pl.col("date").str.slice(0, 4).alias("y"))
                  .group_by("y").agg(pl.col("symbol").n_unique().alias("n_etf"),
                                     pl.len().alias("obs")).sort("y"))
        out[f"fwd{h}"] = {"rev_bucket": bucket_rev(df), "cross": cross(df),
                          "yearly": yearly.to_dicts()}
        print(f"\n===== 未来 {h} 日超额（bp，已减同日截面均值） =====")
        for r in out[f"fwd{h}"]["rev_bucket"]:
            hi = f"{r['hi']:.0%}" if r["hi"] else "∞"
            print(f"  距低点 {r['lo']:.0%}~{hi:>4}  {str(r['bp']):>8}  t={r['t']}  "
                  f"n={r['n']} 月={r['months']}")
        print("  -- 联合（跌/涨） --")
        for r in out[f"fwd{h}"]["cross"]:
            hi = f"{r['hi']:.0%}" if r["hi"] else "∞"
            print(f"  距低点 {r['lo']:.0%}~{hi:>4} {r['side']}  {str(r['bp']):>8}  "
                  f"t={r['t']}  n={r['n']}")

    (OUT / "etf_shape_abs.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
