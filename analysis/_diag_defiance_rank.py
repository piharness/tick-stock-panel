"""辨识度因子：把「容量核心」从离散标签换成「相对板块的抗跌排名」。

为什么要换形态（而不是继续补事件口径）：
  「容量核心」在个股 + 涨停池 254 天窗口下 n_eff 只有 12 个月，结构上不可判定。
  而战法真正的机制主张是「板块分歧时它逆势红盘、修复时它率先领涨」——
  这不是「这只票的属性」，是「它相对板块的行为」。属性可以切阈值，行为只能排序。
  所以把问题从「谁是核心」改成「抗跌排名有没有预测力」，样本从 486 个事件变成数万截面。

两条超额严格分开：
  因子侧：d = 个股当日涨幅 − 该板块当日平均涨幅      （相对**板块**，回答「谁在扛」）
  收益侧：exc20 = 个股 fwd20 − 全市场等权 fwd20      （相对**市场**，回答「买了赚不赚」）
  如果因子和收益都用「相对板块」，板块内会自我抵消，测出来永远是零和。

因子定义（全部 point-in-time，只用 t-1 及之前）：
  score = 过去 20 个交易日里、「板块下跌日」的 d 的均值，且下跌日数 ≥5 才算有效。
         （板块下跌日 = 该概念当日成员平均涨幅 < 0）
  含义：板块跌的时候，它平均多扛了多少 bp。越高越「抗跌」。

检验：
  1. 每个 (板块, 日) 内按 score 分 5 层（只在成员 ≥20 的板块做，否则分层无意义）
  2. 看 5 层的 exc5/10/20 是否单调；Q1(最抗跌) − Q5(最弱) 的差与月度聚簇 t
  3. 控制市值/波动：看各层的中位市值与 |ret20|，判断是不是「低 beta 代理」

数据：stock_dip_panel（ret1/exc/fcap）+ ext_gn_ths 概念（复用 narrow_concepts）+ 涨停池窗口。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.shortline_field import narrow_concepts, _concept_pairs  # noqa: E402

OUT = ROOT / "analysis/_diag_defiance_rank_result.json"
PANEL = ROOT / "data/.scratch/stock_dip_panel.parquet"

LOOKBACK = 20          # 因子的回看窗口
MIN_DOWN_DAYS = 5      # 板块下跌日至少几天，分数才算有效
MIN_MEMBERS = 20       # 板块成员少于 20 不分层
N_BUCKETS = 5


def load_window() -> tuple[pl.DataFrame, pl.DataFrame]:
    files = sorted((ROOT / "data/limit_up_pool").glob("date=*.parquet"))
    lu = pl.concat([
        pl.read_parquet(f).select(["symbol"]).with_columns(
            pl.lit(f.name.split("date=")[1].replace(".parquet", "")).alias("date"))
        for f in files])
    lu = lu.with_columns(pl.col("date").str.to_date("%Y-%m-%d"))
    lo, hi = lu["date"].min(), lu["date"].max()
    panel = pl.read_parquet(PANEL).select(
        ["symbol", "date", "ret1", "exc5", "exc10", "exc20",
         "fwd5", "fwd10", "fwd20", "fcap", "amount", "amt20", "vol20"]
    ).filter((pl.col("date") >= lo) & (pl.col("date") <= hi))
    return lu, panel


def main() -> int:
    t0 = time.time()
    lu, panel = load_window()
    pairs, _ = narrow_concepts(_concept_pairs(ROOT / "data")), None
    # 剔除不是题材的概念（与容量核心同一口径）
    non_theme = ("融资融券", "沪股通", "深股通", "股权转让", "并购重组", "重组", "预增",
                 "预盈", "摘帽", "举牌", "回购", "增持", "次新", "ST", "破净", "高送转", "业绩")
    bad = [c for c in pairs["concept"].unique().to_list() if any(w in c for w in non_theme)]
    pairs = pairs.filter(~pl.col("concept").is_in(bad))
    print(f"concepts={pairs['concept'].n_unique()} dropped={len(bad)}", flush=True)

    df = pairs.join(panel, on="symbol", how="inner").sort(["symbol", "concept", "date"])
    print(f"joined rows={df.height} ({time.time()-t0:.0f}s)", flush=True)

    # 板块当日平均涨幅 → 当日相对板块的超额 d
    theme_ret = df.group_by(["concept", "date"]).agg(
        pl.col("ret1").mean().alias("theme_ret"),
        pl.len().alias("n_members"))
    df = df.join(theme_ret, on=["concept", "date"], how="left")
    df = df.with_columns([
        (pl.col("ret1") - pl.col("theme_ret")).alias("d"),
        pl.when(pl.col("theme_ret") < 0).then(pl.col("ret1") - pl.col("theme_ret"))
        .otherwise(None).alias("d_down"),
    ])
    print(f"  theme_ret done ({time.time()-t0:.0f}s)", flush=True)

    # score = 过去 20 行里「板块下跌日」的 d 均值（shift(1) 排除当日，无前视）
    df = df.with_columns(
        pl.col("d_down").shift(1).over(["symbol", "concept"])
        .rolling_mean(LOOKBACK, min_samples=MIN_DOWN_DAYS).alias("score"))
    df = df.with_columns(
        pl.col("d_down").is_not_null().cast(pl.Int32).shift(1)
        .over(["symbol", "concept"]).rolling_sum(LOOKBACK, min_samples=1).alias("down_n"))
    df = df.filter((pl.col("score").is_not_null()) & (pl.col("down_n") >= MIN_DOWN_DAYS)
                   & (pl.col("n_members") >= MIN_MEMBERS))
    print(f"  scored rows={df.height} ({time.time()-t0:.0f}s)", flush=True)

    # 稳健性变体：不区分涨跌日，直接用「过去 20 日相对板块超额均值」当因子
    df = df.with_columns(
        pl.col("d").shift(1).over(["symbol", "concept"])
        .rolling_mean(LOOKBACK, min_samples=10).alias("score_all"))

    # 去重：一只票一天只留一个板块归属，否则同一票可能同时进 Q1 和 Q5，多空差被稀释。
    # 取「成员数最少」的概念 = 最具体的题材（大概念会把个股行为稀释成板块 β）。
    df = df.sort(["symbol", "date", "n_members"]) \
           .unique(subset=["symbol", "date"], keep="first")
    print(f"  deduped rows={df.height} ({time.time()-t0:.0f}s)", flush=True)

    # 板块内分 5 层（Q1 = score 最高 = 最抗跌）
    df = df.with_columns(
        (pl.col("score").rank("average", descending=True).over(["concept", "date"])
         / pl.len().over(["concept", "date"]) * N_BUCKETS).ceil().clip(1, N_BUCKETS)
        .cast(pl.Int32).alias("q"))

    def stats(sub: pl.DataFrame, tag: str) -> dict:
        d = {"tag": tag, "n": sub.height,
             "n_days": int(sub["date"].n_unique()),
             "n_concepts": int(sub["concept"].n_unique())}
        for h in (5, 10, 20):
            e = sub[f"exc{h}"].drop_nulls()
            if e.len() == 0:
                continue
            a = e.to_numpy()
            d[f"exc{h}_bp"] = round(float(a.mean()) * 1e4, 1)
            d[f"exc{h}_med_bp"] = round(float(np.median(a)) * 1e4, 1)
            d[f"win{h}_pct"] = round(float((a > 0).mean()) * 100, 1)
        d["n_exc20"] = int(sub["exc20"].drop_nulls().len())
        d["med_fcap_yi"] = round(float(sub["fcap"].median()) / 1e8, 0)
        d["med_amp_pct"] = round(float(sub["ret1"].abs().median()) * 100, 2)
        d["med_amt20_yi"] = round(float(sub["amt20"].median()) / 1e8, 1) if "amt20" in sub.columns else None
        return d

    res: dict = {"meta": {"lookback": LOOKBACK, "min_down_days": MIN_DOWN_DAYS,
                          "min_members": MIN_MEMBERS, "n_concepts": int(pairs["concept"].n_unique()),
                          "window": [str(panel["date"].min()), str(panel["date"].max())],
                          "rows_scored": df.height}}

    res["buckets"] = {}
    for q in range(1, N_BUCKETS + 1):
        res["buckets"][f"Q{q}{'(最抗跌)' if q == 1 else '(最弱)' if q == N_BUCKETS else ''}"] = \
            stats(df.filter(pl.col("q") == q), f"Q{q}")

    # 多空：Q1 − Q5，按日聚簇
    def daily_series(q: int, col: str) -> pl.DataFrame:
        return df.filter(pl.col("q") == q).filter(pl.col(col).is_not_null()) \
                 .group_by("date").agg(pl.col(col).mean().alias(f"m{q}"), pl.len().alias(f"n{q}"))
    for h in (5, 20):
        col = f"exc{h}"
        a, b = daily_series(1, col), daily_series(5, col)
        j = a.join(b, on="date").filter((pl.col("n1") >= 5) & (pl.col("n5") >= 5)) \
             .with_columns((pl.col("m1") - pl.col("m5")).alias("d"))
        v = j["d"].drop_nulls().drop_nans().to_numpy()
        res[f"Q1_minus_Q5_h{h}"] = {
            "n_days": int(len(v)),
            "mean_bp": round(float(v.mean()) * 1e4, 1) if len(v) else None,
            "t": round(float(v.mean() / (v.std(ddof=1) / len(v) ** 0.5)), 2)
            if len(v) > 2 and v.std(ddof=1) > 0 else None,
            "n_pos": int((v > 0).sum()) if len(v) else None,
        }

    # 同层内的「板块内」超额也看一下（防止「相对板块」定义把结论做没）
    # 控制市值：分大小盘各看一遍 Q1 vs Q5
    df2 = df.with_columns(
        (pl.col("fcap").rank("average").over("date") / pl.len().over("date")).alias("cap_pct"))
    res["by_cap"] = {}
    for lo, hi, nm in ((0.0, 0.5, "小盘"), (0.5, 1.01, "大盘")):
        sub = df2.filter((pl.col("cap_pct") >= lo) & (pl.col("cap_pct") < hi))
        res["by_cap"][nm] = {
            "Q1": stats(sub.filter(pl.col("q") == 1), f"{nm}·Q1"),
            "Q5": stats(sub.filter(pl.col("q") == 5), f"{nm}·Q5"),
        }

    # 分月：Q1-Q5 的 20 日差
    mj = df.filter(pl.col("exc20").is_not_null()).with_columns(
        pl.col("date").dt.truncate("1mo").alias("mo"))
    agg = mj.group_by(["mo", "q"]).agg(pl.col("exc20").mean().alias("m"), pl.len().alias("n"))
    wide = agg.filter(pl.col("q").is_in([1, 5])) \
               .pivot(index="mo", on="q", values="m", aggregate_function="first")
    if "1" in wide.columns and "5" in wide.columns:
        res["by_month"] = {str(r["mo"])[:7]: round((r["1"] - r["5"]) * 1e4, 1)
                           for r in wide.drop_nulls().iter_rows(named=True)}

    # ---- 变体：全交易日相对超额（不区分涨跌日） ----
    d2 = df.filter(pl.col("score_all").is_not_null())
    d2 = d2.with_columns(
        (pl.col("score_all").rank("average", descending=True).over(["concept", "date"])
         / pl.len().over(["concept", "date"]) * N_BUCKETS).ceil().clip(1, N_BUCKETS)
        .cast(pl.Int32).alias("q2"))
    res["variant_all_days"] = {
        f"Q{i}": stats(d2.filter(pl.col("q2") == i), f"all·Q{i}") for i in range(1, N_BUCKETS + 1)}
    a2 = d2.filter(pl.col("q2") == 1).filter(pl.col("exc20").is_not_null()) \
           .group_by("date").agg(pl.col("exc20").mean().alias("m1"), pl.len().alias("n1"))
    b2 = d2.filter(pl.col("q2") == 5).filter(pl.col("exc20").is_not_null()) \
           .group_by("date").agg(pl.col("exc20").mean().alias("m5"), pl.len().alias("n5"))
    j2 = a2.join(b2, on="date").filter((pl.col("n1") >= 5) & (pl.col("n5") >= 5)) \
           .with_columns((pl.col("m1") - pl.col("m5")).alias("dd"))
    v2 = j2["dd"].drop_nulls().drop_nans().to_numpy()
    res["variant_all_days_Q1_minus_Q5"] = {
        "n_days": int(len(v2)),
        "mean_bp": round(float(v2.mean()) * 1e4, 1) if len(v2) else None,
        "t": round(float(v2.mean() / (v2.std(ddof=1) / len(v2) ** 0.5)), 2)
        if len(v2) > 2 and v2.std(ddof=1) > 0 else None,
        "n_pos": int((v2 > 0).sum()) if len(v2) else None,
    }

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    print(f"\n{time.time()-t0:.0f}s -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
