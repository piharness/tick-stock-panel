"""「短期动量 × 长期反转」在 ETF 截面上的联合形状 —— 为 /etf-lifecycle 选址。

问题不是「两个事实在不在」，而是：页面已有的两个排序轴（`excess_60d` 横向、`dist_from_low`
纵向）能不能拼成一张有符号结构的图？最值钱的形状是哪个？

口径（与 docs/structural-edge 的禁令一致）：
- 一律 **conditional vs conditional**，不给无条件基线；
- 收益一律**截面去均值**（同日全 ETF 均值），把 β 从格子里剥掉；
- 非重叠取样：每只 ETF 每 20 个交易日只取 1 个观测；
- 显著性用**按月聚合后的 t**（日频重叠会让 t 虚高）。

产出 `data/.scratch/regime_falsify/etf_shape.json`。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DAILY = ROOT / "data" / "etf_lifecycle" / "daily.parquet"
OUT = ROOT / "data" / ".scratch" / "regime_falsify"
OUT.mkdir(parents=True, exist_ok=True)

LOOKBACK_REV = 250   # 长期轴：距 250 日低点
LOOKBACK_MOM = 60    # 短期轴：60 日收益
FWD = 20             # 持有期
STEP = 20            # 非重叠取样步长


def build() -> pl.DataFrame:
    df = pl.read_parquet(DAILY)
    df = df.filter(pl.col("close") > 0).sort(["symbol", "date"])
    cnt = df.group_by("symbol").agg(pl.len().alias("n")).filter(pl.col("n") >= 500)
    df = df.join(cnt.select("symbol"), on="symbol", how="inner")

    df = df.with_columns([
        pl.col("close").rolling_min(LOOKBACK_REV, min_samples=LOOKBACK_REV).over("symbol").alias("lo250"),
        pl.col("close").shift(LOOKBACK_MOM).over("symbol").alias("c60"),
        pl.col("close").shift(-FWD).over("symbol").alias("cfwd"),
    ])
    df = df.with_columns([
        (pl.col("close") / pl.col("c60") - 1).alias("mom"),
        (pl.col("close") / pl.col("lo250") - 1).alias("rev"),
        (pl.col("cfwd") / pl.col("close") - 1).alias("fwd"),
    ])
    df = df.with_columns(pl.int_range(pl.len()).over("symbol").alias("i"))
    df = df.filter(
        (pl.col("i") % STEP == 0)
        & pl.col("mom").is_not_null() & pl.col("rev").is_not_null() & pl.col("fwd").is_not_null()
        & pl.col("lo250").is_not_null()
    )
    # 截面去均值：同日全 ETF 平均，剥掉 β
    df = df.with_columns([
        (pl.col("mom") - pl.col("mom").mean().over("date")).alias("mom_x"),
        (pl.col("rev") - pl.col("rev").mean().over("date")).alias("rev_x"),
        (pl.col("fwd") - pl.col("fwd").mean().over("date")).alias("fwd_x"),
    ])
    return df.select(["date", "symbol", "mom", "rev", "mom_x", "rev_x", "fwd", "fwd_x"])


def monthly_t(sub: pl.DataFrame) -> tuple[float, float, int]:
    """按月聚合后求均值与 t（避免日频重叠把 t 拉高）。"""
    if sub.height == 0:
        return (float("nan"), float("nan"), 0)
    m = sub.with_columns(pl.col("date").str.slice(0, 7).alias("m")).group_by("m").agg(
        pl.col("fwd_x").mean().alias("x")).sort("m")
    x = m["x"].to_numpy()
    n = len(x)
    if n < 3:
        return (float(x.mean()) * 100, float("nan"), n)
    t = x.mean() / (x.std(ddof=1) / np.sqrt(n))
    return (float(x.mean()) * 100, float(t), n)


def grid(df: pl.DataFrame, nq: int = 4) -> dict:
    """rev 分位（列）× mom 分位（行）。返回每格的条件期望 + 边际。"""
    # 按「当日截面排名」等分成 nq 档：不产生空格子，也不会因为并列值把边界挤歪
    d = df.with_columns([
        (((pl.col("rev").rank("ordinal").over("date") - 1) * nq
          / pl.col("rev").count().over("date")).floor().cast(pl.Int32)).alias("ri"),
        (((pl.col("mom").rank("ordinal").over("date") - 1) * nq
          / pl.col("mom").count().over("date")).floor().cast(pl.Int32)).alias("mi"),
    ])
    cells = []
    for ri in range(nq):
        for mi in range(nq):
            sub = d.filter((pl.col("ri") == ri) & (pl.col("mi") == mi))
            mean, t, n = monthly_t(sub)
            if sub.height == 0:
                cells.append({"rev_bin": ri, "mom_bin": mi, "mean_bp": None, "t": None,
                              "months": 0, "n_obs": 0, "rev_lo": None, "rev_hi": None,
                              "mom_lo": None, "mom_hi": None})
                continue
            cells.append({"rev_bin": ri, "mom_bin": mi, "mean_bp": round(mean * 100, 1),
                          "t": round(t, 2) if np.isfinite(t) else None, "months": n,
                          "n_obs": int(sub.height),
                          "rev_lo": round(float(sub["rev"].min()), 3), "rev_hi": round(float(sub["rev"].max()), 3),
                          "mom_lo": round(float(sub["mom"].min()), 3), "mom_hi": round(float(sub["mom"].max()), 3)})
    # 边际：只看一个轴
    marg = {}
    for name, col in (("rev", "ri"), ("mom", "mi")):
        rows = []
        for k in range(nq):
            sub = d.filter(pl.col(col) == k)
            mean, t, n = monthly_t(sub)
            key = "rev" if name == "rev" else "mom"
            rows.append({"bin": k,
                         "lo": round(float(sub[key].min()), 3), "hi": round(float(sub[key].max()), 3),
                         "mean_bp": round(mean * 100, 1), "t": round(t, 2) if np.isfinite(t) else None,
                         "months": n})
        marg[name] = rows
    return {"cells": cells, "marginal": marg}


def main() -> None:
    df = build()
    print("样本：", df.height, "条，", df["symbol"].n_unique(), "只，",
          df["date"].min(), "→", df["date"].max())

    out: dict = {"sample": {"n_obs": df.height, "n_symbol": df["symbol"].n_unique(),
                            "start": df["date"].min(), "end": df["date"].max(),
                            "lookback_rev": LOOKBACK_REV, "lookback_mom": LOOKBACK_MOM,
                            "fwd": FWD, "step": STEP}}

    out["full"] = grid(df)
    # 分段稳定性
    for tag, lo, hi in (("2022-2023", "2022-01", "2023-12"), ("2024-2026", "2024-01", "2026-12")):
        sub = df.filter((pl.col("date") >= lo + "-01") & (pl.col("date") <= hi + "-31"))
        if sub.height > 500:
            out[f"seg_{tag}"] = grid(sub)

    # 单轴是否单调：用 8 档看形状
    out["rev_decile"] = grid(df, nq=8)["marginal"]["rev"]
    out["mom_decile"] = grid(df, nq=8)["marginal"]["mom"]

    (OUT / "etf_shape.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")

    print("\n=== 反转轴（距 250 日低点，8 档）===")
    for r in out["rev_decile"]:
        print(f"  [{r['lo']:+.1%},{r['hi']:+.1%}] {r['mean_bp']:+7.1f}bp  t={r['t']}")
    print("\n=== 动量轴（60 日收益，8 档）===")
    for r in out["mom_decile"]:
        print(f"  [{r['lo']:+.1%},{r['hi']:+.1%}] {r['mean_bp']:+7.1f}bp  t={r['t']}")

    print("\n=== 4×4 网格（行=动量从低到高，列=反转从低到高）===")
    cells = {(c["rev_bin"], c["mom_bin"]): c for c in out["full"]["cells"]}
    for mi in range(3, -1, -1):
        row = []
        for ri in range(4):
            c = cells[(ri, mi)]
            row.append(f"{c['mean_bp']:+7.1f}({c['t']:+.1f})" if c.get("t") is not None else "    n/a   ")
        print(f"  mom{mi} " + " ".join(row))


if __name__ == "__main__":
    main()
