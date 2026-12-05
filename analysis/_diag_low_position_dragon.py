"""低位 vs 高位的妖股/龙头：按「位置 × 板数」切开（回应「低位的龙头呢」）。

之前证伪的「龙回头」「错杀承接」都是**高位**涨停/连板（已涨上去 → 见顶补跌）。
本检验把「涨停/连板」按位置切开，看**低位启动**的妖股/龙头是否不同：
  - 低位 = 距一年高点回撤深（dd52 ≤ −30%），长期没涨、上方无套牢盘
  - 高位 = 贴近一年高点（dd52 > −10%），已涨很多
  - 板数 = 首板(boards=1) vs 连板(boards≥2)

2×3 交叉：位置（低/中/高）× 板数（首板/连板），看涨停后 fwd5/fwd20 超额。

口径：涨停日 T 收盘可知 → T+1 收盘买（exc5/exc20 来自 stock_dip_panel，去全市场等权）。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "analysis/_diag_low_position_dragon_result.json"


def load_panel() -> pl.DataFrame:
    p = Path(ROOT, "data/.scratch/stock_dip_panel.parquet")
    return pl.read_parquet(p).select(
        ["symbol", "date", "dd52", "ret60", "ret20", "exc5", "exc20", "p_fcap"])


def load_pool() -> pl.DataFrame:
    files = sorted(Path(ROOT, "data/limit_up_pool").glob("date=*.parquet"))
    parts = []
    for f in files:
        d = pl.read_parquet(f)
        day = f.name.split("date=")[1].replace(".parquet", "")
        cols = [c for c in ["symbol", "boards"] if c in d.columns]
        parts.append(d.select(cols).with_columns(pl.lit(day).alias("date")))
    return pl.concat(parts).with_columns(pl.col("date").cast(pl.Date))


def _ttest(v) -> float:
    import numpy as np
    a = np.asarray([x for x in v if x == x], dtype=float)
    if len(a) < 3:
        return float("nan")
    m, sd = a.mean(), a.std(ddof=1)
    return round(m / (sd / len(a) ** 0.5), 3) if sd > 0 else float("nan")


def main() -> int:
    t0 = time.time()
    panel = load_panel()
    pool = load_pool()

    # 位置分档（dd52 距一年高点回撤）
    pool = pool.join(panel, on=["symbol", "date"], how="inner")
    pool = pool.with_columns(
        pl.when(pl.col("dd52") <= -0.30).then(pl.lit("low"))
        .when(pl.col("dd52") > -0.10).then(pl.lit("high"))
        .otherwise(pl.lit("mid")).alias("pos"),
        pl.when(pl.col("boards") >= 2).then(pl.lit("连板")).otherwise(pl.lit("首板")).alias("board_t"),
    )
    result = {"panel": {"n": pool.height,
                        "pos_dist": pool.group_by("pos").len().to_dicts()},
              "cross": {}, "monthly": {}}
    # 2×3 交叉表
    for pos in ("low", "mid", "high"):
        for b in ("首板", "连板"):
            sub = pool.filter((pl.col("pos") == pos) & (pl.col("board_t") == b))
            e5 = sub["exc5"].drop_nulls()
            e20 = sub["exc20"].drop_nulls()
            result["cross"][f"{pos}_{b}"] = {
                "n": sub.height,
                "fwd5_bp": round(e5.mean() * 1e4, 1) if e5.len() else None,
                "fwd20_bp": round(e20.mean() * 1e4, 1) if e20.len() else None,
            }
    # 位置主效应（不分板数）：low vs high 的 fwd20
    low = pool.filter(pl.col("pos") == "low")
    high = pool.filter(pl.col("pos") == "high")
    result["pos_main"] = {
        "low_fwd20_bp": round(low["exc20"].drop_nulls().mean() * 1e4, 1),
        "low_n": low.height,
        "high_fwd20_bp": round(high["exc20"].drop_nulls().mean() * 1e4, 1),
        "high_n": high.height,
        "diff_bp": round((low["exc20"].drop_nulls().mean()
                          - high["exc20"].drop_nulls().mean()) * 1e4, 1),
    }
    # 按月聚簇：low vs high 的 diff
    low_m = low.with_columns(pl.col("date").dt.truncate("1mo").alias("mo"))
    high_m = high.with_columns(pl.col("date").dt.truncate("1mo").alias("mo"))
    lm = low_m.group_by("mo").agg(pl.col("exc20").mean().alias("a"), pl.len().alias("na"))
    hm = high_m.group_by("mo").agg(pl.col("exc20").mean().alias("b"), pl.len().alias("nb"))
    j = lm.join(hm, on="mo").filter((pl.col("na") >= 5) & (pl.col("nb") >= 5)).with_columns(
        (pl.col("a") - pl.col("b")).alias("diff"))
    if j.height >= 3:
        v = j["diff"].drop_nulls().drop_nans().to_numpy()
        result["monthly"]["low_vs_high"] = {
            "n_months": len(v),
            "mean_bp": round(v.mean() * 1e4, 1),
            "t": round(v.mean() / (v.std(ddof=1) / len(v) ** 0.5), 3) if v.std(ddof=1) > 0 else None,
            "n_pos": int((v > 0).sum()),
        }

    # 稳健性：用 ret60（涨停前60日涨幅）替代 dd52 定义「低位」
    pool = pool.with_columns(
        pl.when(pl.col("ret60") <= -0.10).then(pl.lit("low60"))
        .when(pl.col("ret60") > 0.10).then(pl.lit("high60"))
        .otherwise(pl.lit("mid60")).alias("pos60"),
    )
    result["ret60_cross"] = {}
    for pos in ("low60", "mid60", "high60"):
        sub = pool.filter(pl.col("pos60") == pos)
        result["ret60_cross"][pos] = {
            "n": sub.height,
            "fwd20_bp": round(sub["exc20"].drop_nulls().mean() * 1e4, 1),
        }

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"\n{time.time()-t0:.1f}s -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
