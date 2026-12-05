"""老妖点火的「可执行集」检验：能买到的那批，是不是更差？

用户的三个反驳，逐条变成可检验命题：
  1. 「老妖股不用筛选，本身就在观察池内」——执行成本优势，不是期望优势。
     本检验只能间接回答：把对照从「全市场 never」换成「同价位全体」（你能随便买的基准）。
  2. 「never 池太大，不是可执行集合」——正确。所以对照换成同价位档全体股票。
  3. 「点火这里最拥挤，散户挤不进；挤进去是刻意被允许的」——本检验的核心：
     T+1 收盘能否成交（是否封死），把事件切成「买不到」与「买得到」两组，
     看两组的 exc20 谁更差。若「买得到」那组明显更差 → 拥挤/被选中假说成立。

口径：
  - 事件与主脚本一致（r60 妖性、沉寂≥180 日、点火=当日≥9.5% 且前 60 日无≥9.5%）。
  - T+1 封死：收盘涨幅 ≥9.5% 且 close==high（收盘在涨停价）→ 收盘买不到。
  - T+1 炸板：涨幅 ≥9.5% 但 close < high → 尾盘打开，能买到。
  - T+1 一字：high==low 且涨幅≥9.5% → 开盘即封，全天无振幅。
  - gap = T+1 开盘 / T 收盘 - 1，衡量「你在次日开盘就得多付多少」。
  - exc20 仍是 T+1 收盘买 → T+21 收盘卖，减全市场等权。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analysis"))
from _diag_old_demon import build_features, summarize  # noqa: E402

OUT = ROOT / "analysis/_diag_old_demon_exec_result.json"
PANEL = ROOT / "data/.scratch/stock_dip_panel.parquet"


def load_kline_ohlc() -> pl.DataFrame:
    files = [f for f in sorted((ROOT / "data/kline_daily_enriched").glob("date=*/part.parquet"))
             if f.parent.name.split("date=")[1] >= "2012-01-01"]
    parts = [pl.read_parquet(f).select(
        ["symbol", "date", "raw_close", "close", "open", "high", "low",
         "amount", "turnover_rate"]) for f in files]
    return pl.concat(parts).sort(["symbol", "date"])


def main() -> int:
    t0 = time.time()
    kl = load_kline_ohlc()
    kl = build_features(kl, "r60")
    kl = kl.with_columns([
        pl.col("open").shift(-1).over("symbol").alias("o1"),
        pl.col("high").shift(-1).over("symbol").alias("h1"),
        pl.col("low").shift(-1).over("symbol").alias("l1"),
        pl.col("close").shift(-1).over("symbol").alias("c1"),
        pl.col("ret1").shift(-1).over("symbol").alias("r1"),
    ]).with_columns([
        (pl.col("o1") / pl.col("close") - 1).alias("gap"),
        ((pl.col("r1") >= 0.095) & (pl.col("c1") >= pl.col("h1") - 1e-6)).fill_null(False).alias("next_sealed"),
        ((pl.col("h1") <= pl.col("l1") + 1e-6) & (pl.col("r1") >= 0.095)).fill_null(False).alias("next_oneword"),
        ((pl.col("r1") >= 0.095) & (pl.col("c1") < pl.col("h1") - 1e-6)).fill_null(False).alias("next_blasted"),
    ])

    panel = pl.read_parquet(PANEL).select(["symbol", "date", "exc5", "exc10", "exc20", "fwd5", "fwd10", "fwd20", "fcap20"])
    df = kl.join(panel, on=["symbol", "date"], how="inner").sort(["symbol", "date"])
    first_day = df.group_by("symbol").agg(pl.col("date").min().alias("first_day"))
    df = df.join(first_day, on="symbol", how="left").with_columns(
        (pl.col("date") - pl.col("first_day")).dt.total_days().alias("days_listed"))

    old = df.filter(pl.col("since_b").is_in(["180-360", "360-720", "old720+"]))
    oldf = old.filter(pl.col("fire"))
    neverf = df.filter((pl.col("since_b") == "never") & pl.col("fire")
                       & (pl.col("days_listed") >= 250))

    res: dict = {"meta": {"rows": df.height, "events_old": oldf.height,
                          "events_never": neverf.height,
                          "date_max": str(df["date"].max())}}

    # ---- A. 拥挤度：老妖点火 vs 普通点火，次日封死/一字/炸板率 ----
    def crowd(s: pl.DataFrame) -> dict:
        n = s.height
        return {
            "n": n,
            "next_sealed_pct": round(s.filter(pl.col("next_sealed")).height / n * 100, 1),
            "next_oneword_pct": round(s.filter(pl.col("next_oneword")).height / n * 100, 1),
            "next_blasted_pct": round(s.filter(pl.col("next_blasted")).height / n * 100, 1),
            "gap_mean_pct": round(s["gap"].drop_nulls().mean() * 100, 2),
            "gap_med_pct": round(s["gap"].drop_nulls().median() * 100, 2),
            "gap_gt3_pct": round((s["gap"] > 0.03).mean() * 100, 1),
        }
    res["A_crowding"] = {"old_fire": crowd(oldf), "never_fire": crowd(neverf)}

    # ---- B. 可执行集：买得到 vs 买不到 ----
    def split(s: pl.DataFrame, tag: str) -> dict:
        return {
            "all": summarize(s, f"{tag}·全体"),
            "tradable": summarize(s.filter(~pl.col("next_sealed")), f"{tag}·T+1可成交"),
            "sealed": summarize(s.filter(pl.col("next_sealed")), f"{tag}·T+1封死(买不到)"),
            "blasted": summarize(s.filter(pl.col("next_blasted")), f"{tag}·T+1炸板"),
        }
    b = split(oldf, "老妖点火")
    for k in list(b):
        if k != "all":
            d = b[k]
            d["diff_vs_all_bp"] = round((d["exc20_bp"] or 0) - (b["all"]["exc20_bp"] or 0), 1)
    res["B_executable"] = b

    # ---- C. 次日开盘缺口分档（你实际得多付多少） ----
    res["C_by_gap"] = {}
    for lo_g, hi_g, name in ((-9.9, 0.0, "低开(<0)"), (0.0, 0.03, "平开0-3%"),
                             (0.03, 0.07, "高开3-7%"), (0.07, 9.9, "高开>7%")):
        sub = oldf.filter((pl.col("gap") >= lo_g) & (pl.col("gap") < hi_g))
        e, f = sub["exc20"].drop_nulls(), sub["fwd20"].drop_nulls()
        res["C_by_gap"][name] = {
            "n": sub.height,
            "exc20_bp": round(e.mean() * 1e4, 1) if e.len() else None,
            "med_bp": round(e.median() * 1e4, 1) if e.len() else None,
            "win_pct": round((e > 0).mean() * 100, 1) if e.len() else None,
            "fwd20_pct": round(f.mean() * 100, 2) if f.len() else None,
        }

    # ---- D. 换对照：老妖点火 vs 同价位全体（你能随便买的基准） ----
    res["D_vs_price_bucket_all"] = {}
    for p in ("lt5", "5-15", "gt15"):
        a = oldf.filter(pl.col("price_b") == p)["exc20"].drop_nulls()
        base = df.filter(pl.col("price_b") == p)["exc20"].drop_nulls()
        res["D_vs_price_bucket_all"][p] = {
            "old_fire_bp": round(a.mean() * 1e4, 1), "old_n": a.len(),
            "bucket_all_bp": round(base.mean() * 1e4, 1), "bucket_n": base.len(),
            "diff_bp": round((a.mean() - base.mean()) * 1e4, 1),
        }

    # ---- E. 老妖「安静」vs 同价位全体（标签的净效应，去掉点火） ----
    res["E_quiet_vs_bucket"] = {}
    oldq = old.filter(~pl.col("fire"))
    for p in ("lt5", "5-15", "gt15"):
        a = oldq.filter(pl.col("price_b") == p)["exc20"].drop_nulls()
        base = df.filter(pl.col("price_b") == p)["exc20"].drop_nulls()
        res["E_quiet_vs_bucket"][p] = {
            "old_quiet_bp": round(a.mean() * 1e4, 1), "n": a.len(),
            "bucket_all_bp": round(base.mean() * 1e4, 1),
            "diff_bp": round((a.mean() - base.mean()) * 1e4, 1),
        }

    # ---- F. 「买得到的涨停日」——T+1 炸板那批的次日开盘溢价 ----
    #      正面回答「挤进去是刻意被允许的」：炸板日买入，吃的就是放你进来的那口
    res["F_note"] = ("T+1 封死组是理论上不可成交的收益（计入 all 会高估）；"
                     "tradable 组才是散户能实现的。两者之差 = 拥挤度对结论的修正方向。")

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    print(f"\n{time.time()-t0:.0f}s -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
