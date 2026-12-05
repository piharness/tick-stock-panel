"""低位老妖股检验：妖性（历史最大连板）× 低位（dd52 深跌）→ 未来超额。

用户直觉：老妖股有「股性记忆」——散户记得它、游资记得它，跌到低位后容易再次被点火。
（案例：常山北明 2025 炒到 28 元 → 跌 63.5% 到 10 元 → 反弹到 24 元）

与「龙回头」区分：龙回头 = 龙头「刚见顶」就接（飞刀，已证伪负）；本检验 = 妖股「跌透到低位」
之后的表现。

口径：
  - 妖性 = 全量日K(2012-2026)每只股票历史最大连板 max_boards
  - 低位 = dd52（距250日高点回撤）<= -50%
  - 隔离「最近见顶」：近 60 日无连板（consecutive_limit_ups==0）
  - 因变量 = exc20（T+1 收盘买，去全市场等权）
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "analysis/_diag_old_demon_result.json"


def load_max_boards() -> pl.DataFrame:
    """每只股票历史最大连板数（全量）。"""
    files = sorted(Path(ROOT, "data/kline_daily_enriched").glob("date=*/part.parquet"))
    parts = [pl.read_parquet(f).select(["symbol", "consecutive_limit_ups"]) for f in files]
    kl = pl.concat(parts)
    return kl.group_by("symbol").agg(
        pl.col("consecutive_limit_ups").max().alias("max_boards"))


def load_panel() -> pl.DataFrame:
    """复用 stock_dip_panel（有 dd52 / exc20 / exc5 / fcap20 / p_fcap）。"""
    p = Path(ROOT, "data/.scratch/stock_dip_panel.parquet")
    return pl.read_parquet(p)


def main() -> int:
    t0 = time.time()
    mx = load_max_boards()
    df = load_panel().join(mx, on="symbol", how="left")

    # 妖性分档
    df = df.with_columns(
        pl.when(pl.col("max_boards") >= 7).then(pl.lit("7+板"))
        .when(pl.col("max_boards") >= 5).then(pl.lit("5-6板"))
        .when(pl.col("max_boards") >= 3).then(pl.lit("3-4板"))
        .otherwise(pl.lit("1-2板")).alias("demon")
    )
    # 近 60 日无连板（隔离「最近见顶」）：需要面板里的连板字段——面板没有，改用 close 涨幅近似
    # stock_dip_panel 无 consecutive_limit_ups，用 ret20>+30%（近20日大涨=最近被炒）做隔离
    df = df.with_columns((pl.col("ret20") > 0.30).alias("recent_spike"))

    result: dict = {"cross": {}, "deep_dive_by_demon": {}}

    # 完整交叉：dd52 3 档 × 妖性 4 档 → exc20
    dd_bucket = (pl.when(pl.col("dd52") <= -0.50).then(pl.lit("深跌≤-50%"))
                 .when(pl.col("dd52") <= -0.20).then(pl.lit("中跌-50~-20%"))
                 .otherwise(pl.lit("浅跌>-20%")))
    df = df.with_columns(dd_bucket.alias("dd_bucket"))
    for dd, ddg in df.group_by("dd_bucket"):
        for dem, demg in ddg.group_by("demon"):
            sub = demg.filter(~pl.col("recent_spike"))
            e = sub["exc20"].drop_nulls()
            result["cross"][f"{dd[0]}_{dem[0]}"] = {
                "n": sub.height, "exc20_bp": round(e.mean() * 1e4, 1) if e.len() else None}

    # 深跌档内：妖性梯度 + 近60日隔离
    deep = df.filter((pl.col("dd52") <= -0.50) & (~pl.col("recent_spike")))
    for dem, demg in deep.group_by("demon"):
        e = demg["exc20"].drop_nulls()
        e5 = demg["exc5"].drop_nulls()
        result["deep_dive_by_demon"][dem[0]] = {
            "n": demg.height, "n_symbols": demg["symbol"].n_unique(),
            "exc5_bp": round(e5.mean() * 1e4, 1), "exc20_bp": round(e.mean() * 1e4, 1),
            "med_fcap20": round(demg["fcap20"].median() / 1e8, 1),  # 亿元
        }

    # 深跌档：妖性 × 市值（控制小市值混淆）
    deep = deep.with_columns(
        (pl.col("fcap20").rank("average").over("date") / pl.len().over("date") * 3)
        .floor().clip(0, 2).cast(pl.Int32).alias("cap_t"))
    result["deep_dive_cap"] = {}
    for cap in (0, 1, 2):
        a = deep.filter((pl.col("cap_t") == cap) & (pl.col("max_boards") >= 5))["exc20"].drop_nulls()
        b = deep.filter((pl.col("cap_t") == cap) & (pl.col("max_boards") <= 2))["exc20"].drop_nulls()
        result["deep_dive_cap"][f"cap{cap}"] = {
            "demon_bp": round(a.mean() * 1e4, 1), "demon_n": a.len(),
            "nondemon_bp": round(b.mean() * 1e4, 1), "nondemon_n": b.len(),
            "diff_bp": round((a.mean() - b.mean()) * 1e4, 1),
        }

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"\n{time.time()-t0:.1f}s -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
