"""错杀承接：用「涨停原因」维度把跌停样本切开（候选 1，hotmoney-stock-picking.md）。

背景：`limitdown-reversal-verdict.md` 已证伪「无差别跌停翘板」——分水岭是封单厚度，
不是翘板次数。市场一致称「错杀承接」是量化冲击下最抗衰减的手法。
本脚本的假设：**跌停 ≠ 都该躲**。若一只票跌停前近期有过涨停（有题材/逻辑支撑），
它的跌停可能是「错杀」（情绪踩踏而非基本面恶化），后续修复应强于「无涨停痕迹」的票。

分组（冻结）：
  错杀组   = 首日跌停，且 T-10..T-1 交易日内在涨停池出现过（有涨停原因）
  无逻辑组 = 首日跌停，且 T-10..T-1 交易日无涨停记录
因变量：fwd5 / fwd20 超额（T+1 收盘买，去全市场等权）
判据（冻结）：错杀组 fwd 超额 > 无逻辑组；两组差按月聚簇 t 检验。

样本窗口受涨停池限制（2025-11-19 起），跌停日须 ≥ 2025-11-29 才保证前 10 日可判。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "analysis/_diag_wrong_kill_result.json"
EPS = 1e-12
LOOKBACK = 10  # 前 10 个交易日


def load_pool() -> pl.DataFrame:
    files = sorted(Path(ROOT, "data/limit_up_pool").glob("date=*.parquet"))
    parts = []
    for f in files:
        d = pl.read_parquet(f)
        day = f.name.split("date=")[1].replace(".parquet", "")
        cols = [c for c in ["symbol", "reason"] if c in d.columns]
        parts.append(d.select(cols).with_columns(pl.lit(day).alias("date")))
    pool = pl.concat(parts)
    pool = pool.with_columns(pl.col("date").cast(pl.Date)).select(["symbol", "date"]).unique()
    return pool


def load_kline() -> pl.DataFrame:
    files = sorted(Path(ROOT, "data/kline_daily_enriched").glob("date=*/part.parquet"))
    files = [f for f in files if f.parent.name.split("date=")[1] >= "2025-11-19"]
    parts = []
    for f in files:
        parts.append(pl.read_parquet(f).select(
            ["symbol", "date", "close", "consecutive_limit_downs", "change_pct"]))
    kl = pl.concat(parts).sort(["symbol", "date"]).with_columns(
        pl.col("date").cast(pl.Date))
    c = pl.col("close")
    # fwd: T+1 收盘买 → T+6 / T+21 收盘卖
    kl = kl.with_columns([
        (c.shift(-6).over("symbol") / c.shift(-1).over("symbol") - 1).alias("fwd5"),
        (c.shift(-21).over("symbol") / c.shift(-1).over("symbol") - 1).alias("fwd20"),
    ])
    for h in (5, 20):
        mkt = kl.group_by("date").agg(pl.col(f"fwd{h}").mean().alias(f"mkt{h}"))
        kl = kl.join(mkt, on="date", how="left").with_columns(
            (pl.col(f"fwd{h}") - pl.col(f"mkt{h}")).alias(f"exc{h}"))
    # 全市场等权当日涨跌幅（区分「系统性恐慌」vs「个股独立利空」）
    mkt_ret = kl.group_by("date").agg(pl.col("change_pct").mean().alias("mkt_ret1"))
    kl = kl.join(mkt_ret, on="date", how="left")
    return kl


def main() -> int:
    t0 = time.time()
    pool = load_pool()
    kl = load_kline()

    # 首日跌停（consecutive_limit_downs == 1），且 date 够晚（前 10 日可判）
    min_date = "2025-11-29"
    dt = kl.filter((pl.col("consecutive_limit_downs") == 1)
                   & (pl.col("date") >= pl.lit(min_date).str.to_date()))

    # 每个 symbol 的涨停日集合（用 join 判断 T-10..T-1 是否涨停）
    # 做法：pool 每条（symbol, limit_date）与 dt 每条（symbol, date）按 symbol join，
    # 筛选 0 < date-limit_date <= 10 自然日 → 但要用交易日，这里用自然日近似并注明。
    pool_l = pool.rename({"date": "limit_date"})
    j = dt.select(["symbol", "date"]).join(pool_l, on="symbol", how="left")
    j = j.with_columns((pl.col("date") - pl.col("limit_date")).dt.total_days().alias("gap"))
    hit = j.filter((pl.col("gap") > 0) & (pl.col("gap") <= LOOKBACK * 2)).select(
        ["symbol", "date"]).unique().with_columns(pl.lit(True).alias("has_limit"))
    dt = dt.join(hit, on=["symbol", "date"], how="left").with_columns(
        pl.col("has_limit").fill_null(False))

    n_ok = dt.height
    n_hit = int(dt.filter(pl.col("has_limit"))["symbol"].n_unique())
    result = {
        "panel": {"n_dt": n_ok, "n_hit_stocks": n_hit,
                  "n_hit_rows": int(dt.filter(pl.col("has_limit")).height),
                  "n_nohit_rows": int(dt.filter(~pl.col("has_limit")).height),
                  "min_date": min_date},
        "groups": {},
        "cross_2x2": {},
        "by_reason_hit": {},
    }
    # 分组对比（原口径：有/无涨停痕迹）
    for h in (5, 20):
        a = dt.filter(pl.col("has_limit"))[f"exc{h}"].drop_nulls()
        b = dt.filter(~pl.col("has_limit"))[f"exc{h}"].drop_nulls()
        result["groups"][f"fwd{h}"] = {
            "wrong_kill_bp": round(a.mean() * 1e4, 1),
            "wrong_kill_n": a.len(),
            "no_logic_bp": round(b.mean() * 1e4, 1),
            "no_logic_n": b.len(),
            "diff_bp": round((a.mean() - b.mean()) * 1e4, 1),
        }

    # 2×2 交叉表：涨停痕迹 × 大盘暴跌（系统性恐慌 vs 个股独立利空）
    # 大盘暴跌阈值：全市场等权当日 <= -2%
    dt = dt.with_columns(
        pl.when(pl.col("mkt_ret1") <= -0.02).then(1)
        .when(pl.col("mkt_ret1") > -0.01).then(0)
        .otherwise(2).alias("mkt_bucket")
    )
    buckets = {0: "market_calm", 1: "market_crash", 2: "market_mild"}
    for mb, mb_name in buckets.items():
        for hl, hl_name in ((True, "has_limit"), (False, "no_limit")):
            sub = dt.filter((pl.col("mkt_bucket") == mb) & (pl.col("has_limit") == hl))
            e5 = sub["exc5"].drop_nulls()
            e20 = sub["exc20"].drop_nulls()
            result["cross_2x2"][f"{mb_name}_{hl_name}"] = {
                "n": sub.height,
                "fwd5_bp": round(e5.mean() * 1e4, 1) if e5.len() else None,
                "fwd20_bp": round(e20.mean() * 1e4, 1) if e20.len() else None,
            }

    # 按月聚簇的 diff t（错杀组 = 有涨停 + 大盘暴跌；对照 = 无涨停 + 大盘暴跌）
    crash = dt.filter(pl.col("mkt_bucket") == 1)
    crash_m = crash.with_columns(pl.col("date").dt.truncate("1mo").alias("mo"))
    by_mo = []
    for mo, g in crash_m.group_by("mo"):
        a = g.filter(pl.col("has_limit"))["exc20"].drop_nulls()
        b = g.filter(~pl.col("has_limit"))["exc20"].drop_nulls()
        if a.len() >= 3 and b.len() >= 3:
            by_mo.append({"mo": str(mo[0])[:7], "hit": a.mean(), "nohit": b.mean(),
                          "diff": a.mean() - b.mean()})
    diffs = pl.DataFrame(by_mo)
    if diffs.height >= 3:
        v = diffs["diff"].to_numpy()
        result["monthly_diff_crash"] = {
            "n_months": len(v),
            "mean_bp": round(v.mean() * 1e4, 1),
            "t": round(v.mean() / (v.std(ddof=1) / len(v) ** 0.5), 3) if v.std(ddof=1) > 0 else None,
            "n_pos": int((v > 0).sum()),
        }

    # 大盘暴跌 vs 平稳的对比（不区分涨停痕迹）—— 这才是真正的「错杀」维度
    for h in (5, 20):
        crash_all = dt.filter(pl.col("mkt_bucket") == 1)[f"exc{h}"].drop_nulls()
        calm_all = dt.filter(pl.col("mkt_bucket") == 0)[f"exc{h}"].drop_nulls()
        result["cross_2x2"][f"crash_vs_calm_fwd{h}"] = {
            "crash_bp": round(crash_all.mean() * 1e4, 1),
            "crash_n": crash_all.len(),
            "calm_bp": round(calm_all.mean() * 1e4, 1),
            "calm_n": calm_all.len(),
            "diff_bp": round((crash_all.mean() - calm_all.mean()) * 1e4, 1),
        }

    # 大盘暴跌 vs 平稳 的按月聚簇 diff t
    cm = dt.filter(pl.col("mkt_bucket").is_in([0, 1])).with_columns(
        pl.col("date").dt.truncate("1mo").alias("mo"))
    by_mo2 = []
    for mo, g in cm.group_by("mo"):
        a = g.filter(pl.col("mkt_bucket") == 1)["exc20"].drop_nulls()
        b = g.filter(pl.col("mkt_bucket") == 0)["exc20"].drop_nulls()
        if a.len() >= 3 and b.len() >= 3:
            by_mo2.append({"mo": str(mo[0])[:7], "crash": a.mean(), "calm": b.mean(),
                           "diff": a.mean() - b.mean()})
    diffs2 = pl.DataFrame(by_mo2)
    if diffs2.height >= 3:
        v = diffs2["diff"].to_numpy()
        result["monthly_diff_crash_vs_calm"] = {
            "n_months": len(v),
            "mean_bp": round(v.mean() * 1e4, 1),
            "t": round(v.mean() / (v.std(ddof=1) / len(v) ** 0.5), 3) if v.std(ddof=1) > 0 else None,
            "n_pos": int((v > 0).sum()),
        }

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"\n{time.time()-t0:.1f}s -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
