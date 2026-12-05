"""容量核心战法：主线题材 + 高成交额中军 + 趋势龙头，按板块口径实测。

战法原文（2026-09 成型，替代小票连板）：
  板块：当日板块涨停 ≥10 家、有政策/产业催化、大盘共振
  容量：启动期单日成交额 ≥20 亿；确立后稳定 30–120 亿；流通市值 ≥80 亿
  核心：板块分歧时逆势红盘 / 修复时率先领涨 / 每次回流涨幅第一（辨识度）
  趋势：站稳年线、5/10/20 多头排列、主升不破 5 日线

可检验化的三步（板块口径，复用仓库唯一实现）：
  1. 板块 = 同花顺窄概念（`shortline_field.narrow_concepts`，4–300 成员，排除宽基）
     额外剔除「不是题材」的概念（股权转让/并购重组/预增/摘帽/回购…），与 reason_themes.STOP_TOKENS 同精神。
  2. 主线 = 该概念当日涨停家数 ≥10（涨停池 254 天，reason 覆盖率 >0.9）
  3. 核心 = 该概念成员中，流通市值 ≥80 亿 + 当日成交额 ≥20 亿 + **板块内成交额第一**的那只

三个对照（分离「主线」与「容量」两个因素）：
  A 主线核心        = 主线概念里的成交额第一（且达标）
  B 主线非核心      = 同一主线概念里、同样 ≥80 亿的大票，但不是第一
  C 非主线同容量    = 成交额 ≥20 亿 + 流通 ≥80 亿，但不属于当日任何主线概念
  D 同容量全体      = 所有 ≥80 亿 & ≥20 亿的票（不区分主线）

收益：exc5/10/20 来自 stock_dip_panel（T 日收盘可知 → T+1 收盘买，去全市场等权）。
已知边界：panel 的 exc20 有效到 2026-10-23（未来 20 日数据不足），exc5 到 11-13。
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

OUT = ROOT / "analysis/_diag_capacity_core_result.json"
PANEL = ROOT / "data/.scratch/stock_dip_panel.parquet"

#: 涨停 ≥10 家才算「主线」
MAIN_MIN_LU = 10
#: 容量核心的硬门槛
MIN_FCAP = 80e8        # 流通市值 ≥80 亿
MIN_AMT = 20e8         # 当日成交额 ≥20 亿（战法「启动期」）

#: 不是题材的概念名（含任一即剔除）。与 reason_themes.STOP_TOKENS 同精神：
#: 把它们当板块名，读者得不到「在炒什么」。
NON_THEME_WORDS = (
    "融资融券", "沪股通", "深股通", "股权转让", "并购重组", "重组", "预增", "预盈",
    "摘帽", "举牌", "回购", "增持", "次新", "ST", "破净", "高送转", "业绩",
)


def load_concepts() -> tuple[pl.DataFrame, list[str]]:
    pairs = narrow_concepts(_concept_pairs(ROOT / "data"))
    bad = [c for c in pairs["concept"].unique().to_list()
           if any(w in c for w in NON_THEME_WORDS)]
    kept = pairs.filter(~pl.col("concept").is_in(bad))
    return kept, sorted(bad)


def load_lu() -> pl.DataFrame:
    parts = []
    for f in sorted((ROOT / "data/limit_up_pool").glob("date=*.parquet")):
        day = f.name.split("date=")[1].replace(".parquet", "")
        parts.append(pl.read_parquet(f).select(["symbol", "boards"])
                     .with_columns(pl.lit(day).alias("date")))
    return pl.concat(parts).with_columns(pl.col("date").str.to_date("%Y-%m-%d"))


def load_trend() -> pl.DataFrame:
    """趋势条件：站稳年线 + 5/10/20/60/120 多头（战法原文的「趋势标准」）。

    前复权 close 算均线；均线窗口需要 250 日历史，所以从 2024-06 起读。
    """
    files = [f for f in sorted((ROOT / "data/kline_daily_enriched").glob("date=*/part.parquet"))
             if f.parent.name.split("date=")[1] >= "2024-06-01"]
    kl = pl.concat([pl.read_parquet(f).select(["symbol", "date", "close"]) for f in files]
                   ).sort(["symbol", "date"])
    kl = kl.with_columns([
        pl.col("close").rolling_mean(20).over("symbol").alias("ma20"),
        pl.col("close").rolling_mean(60).over("symbol").alias("ma60"),
        pl.col("close").rolling_mean(120).over("symbol").alias("ma120"),
        pl.col("close").rolling_mean(250).over("symbol").alias("ma250"),
    ])
    return kl.with_columns((
        (pl.col("close") > pl.col("ma20")) & (pl.col("ma20") > pl.col("ma60"))
        & (pl.col("ma60") > pl.col("ma120")) & (pl.col("ma120") > pl.col("ma250"))
    ).fill_null(False).alias("trend_ok")).select(["symbol", "date", "trend_ok"])


def stats(sub: pl.DataFrame, tag: str) -> dict:
    d = {"tag": tag, "n": sub.height, "n_days": int(sub["date"].n_unique()),
         "n_symbols": int(sub["symbol"].n_unique())}
    for h in (5, 10, 20):
        e = sub[f"exc{h}"].drop_nulls()
        f = sub[f"fwd{h}"].drop_nulls()
        if e.len() == 0:
            d[f"exc{h}_bp"] = None
            continue
        a = e.to_numpy()
        d[f"exc{h}_bp"] = round(float(a.mean()) * 1e4, 1)
        d[f"exc{h}_med_bp"] = round(float(np.median(a)) * 1e4, 1)
        d[f"win{h}_pct"] = round(float((a > 0).mean()) * 100, 1)
        d[f"fwd{h}_pct"] = round(float(f.mean()) * 100, 2) if f.len() else None
    if sub.height:
        d["med_amt_yi"] = round(float(sub["amount"].median()) / 1e8, 1)
        d["med_fcap_yi"] = round(float(sub["fcap"].median()) / 1e8, 0)
    return d


def monthly_diff(a: pl.DataFrame, b: pl.DataFrame, col: str = "exc20") -> dict:
    def agg(x):
        return x.filter(pl.col(col).is_not_null()) \
                .with_columns(pl.col("date").dt.truncate("1mo").alias("mo")) \
                .group_by("mo").agg(pl.col(col).mean().alias("m"), pl.len().alias("n"))
    ma, mb = agg(a), agg(b)
    j = ma.join(mb, on="mo", suffix="_b").filter(
        (pl.col("n") >= 3) & (pl.col("n_b") >= 3)).with_columns(
        (pl.col("m") - pl.col("m_b")).alias("d"))
    v = j["d"].drop_nulls().drop_nans().to_numpy()
    if len(v) < 3:
        return {"n_months": len(v), "t": None}
    return {"n_months": len(v), "mean_diff_bp": round(float(v.mean()) * 1e4, 1),
            "t": round(float(v.mean() / (v.std(ddof=1) / len(v) ** 0.5)), 2),
            "n_pos": int((v > 0).sum())}


def main() -> int:
    t0 = time.time()
    pairs, dropped = load_concepts()
    lu = load_lu()
    lu_lo, lu_hi = lu["date"].min(), lu["date"].max()
    panel = pl.read_parquet(PANEL).select(
        ["symbol", "date", "amount", "fcap", "close",
         "exc5", "exc10", "exc20", "fwd5", "fwd10", "fwd20", "dd52", "ret20"]
    ).filter((pl.col("date") >= lu_lo) & (pl.col("date") <= lu_hi))

    trend = load_trend()
    print(f"trend rows={trend.height}", flush=True)

    # ---- 主线：每日每概念涨停家数 ----
    lu_c = lu.join(pairs, on="symbol", how="inner")          # 涨停股 × 它的概念
    cnt = lu_c.group_by(["date", "concept"]).agg(pl.len().alias("lu_n"))
    main_th = cnt.filter(pl.col("lu_n") >= MAIN_MIN_LU)      # 主线概念（当日）
    print(f"concepts kept={pairs['concept'].n_unique()} dropped={len(dropped)} "
          f"main_themes={main_th.height} days={main_th['date'].n_unique()}", flush=True)

    # ---- 板块全成员 × 当日行情（只要 ≥80 亿的大票） ----
    mem = pairs.join(panel, on="symbol", how="inner") \
               .filter(pl.col("fcap") >= MIN_FCAP)
    # 每(日,概念)成交额第一 = 容量核心
    core = mem.group_by(["date", "concept"]).agg(
        pl.all().sort_by("amount").last()).filter(pl.col("amount") >= MIN_AMT)
    core = core.join(main_th, on=["date", "concept"], how="inner")
    # 同概念、同样 ≥80 亿、但不是核心
    noncore = mem.join(
        core.select(["date", "concept", "symbol"]).rename({"symbol": "core_sym"}),
        on=["date", "concept"], how="left").filter(
        pl.col("core_sym").is_null() | (pl.col("symbol") != pl.col("core_sym"))) \
        .join(main_th, on=["date", "concept"], how="inner")

    # ---- C 非主线同容量 / D 同容量全体 ----
    big = panel.filter((pl.col("fcap") >= MIN_FCAP) & (pl.col("amount") >= MIN_AMT))
    in_main = big.join(pairs, on="symbol", how="inner") \
                 .join(main_th.select(["date", "concept"]), on=["date", "concept"],
                       how="inner").select(["symbol", "date"]).unique()
    big = big.join(in_main.with_columns(pl.lit(True).alias("in_main")),
                   on=["symbol", "date"], how="left")
    off_main = big.filter(pl.col("in_main").is_null())

    # 去重：一只票一天可能落在多个主线概念里，按「最强归属」只留一次
    A_keys = core.select(["symbol", "date", "concept"]).unique(subset=["symbol", "date"], keep="first")
    cols = ["symbol", "date", "amount", "fcap", "exc5", "exc10", "exc20",
            "fwd5", "fwd10", "fwd20", "dd52", "ret20"]
    A = core.select(cols + ["concept"]).unique(subset=["symbol", "date"], keep="first") \
            .join(trend, on=["symbol", "date"], how="left")
    B = noncore.select(cols + ["concept"]).unique(subset=["symbol", "date"], keep="first") \
               .join(trend, on=["symbol", "date"], how="left")
    big = big.join(trend, on=["symbol", "date"], how="left")
    off_main = off_main.join(trend, on=["symbol", "date"], how="left")

    res: dict = {"meta": {"main_min_lu": MAIN_MIN_LU, "min_fcap_yi": MIN_FCAP / 1e8,
                          "min_amt_yi": MIN_AMT / 1e8,
                          "concepts_kept": int(pairs["concept"].n_unique()),
                          "concepts_dropped": dropped,
                          "lu_days": int(lu["date"].n_unique()),
                          "window": [str(lu["date"].min()), str(lu["date"].max())]}}

    res["groups"] = {
        "A_主线核心": stats(A, "A 主线核心"),
        "B_主线非核心": stats(B, "B 主线非核心"),
        "C_非主线同容量": stats(off_main, "C 非主线同容量"),
        "D_同容量全体": stats(big, "D 同容量全体"),
    }

    # ---- 诊断：核心买入日是不是「自己也在涨停」？位置有多高？ ----
    lu_key = lu.select(["symbol", "date"]).unique().with_columns(pl.lit(True).alias("in_lu"))
    A_diag = A.join(lu_key, on=["symbol", "date"], how="left")
    B_diag = B.join(lu_key, on=["symbol", "date"], how="left")
    def diag(x: pl.DataFrame) -> dict:
        return {
            "n": x.height,
            "in_limitup_pct": round(float(x["in_lu"].fill_null(False).mean()) * 100, 1),
            "ret20_med_pct": round(float(x["ret20"].drop_nulls().median()) * 100, 1),
            "dd52_med_pct": round(float(x["dd52"].drop_nulls().median()) * 100, 1),
            "boards_ge3_pct": None,
        }
    res["diag_position"] = {"A_主线核心": diag(A_diag), "B_主线非核心": diag(B_diag)}
    # 核心若自己在涨停，则按「是否涨停」再切一刀
    res["A_by_in_lu"] = {
        "涨停": stats(A_diag.filter(pl.col("in_lu").fill_null(False)), "A·当日涨停"),
        "未涨停": stats(A_diag.filter(~pl.col("in_lu").fill_null(False)), "A·当日未涨停"),
    }

    # ---- 趋势条件（战法「站稳年线 + 均线多头」） ----
    res["A_with_trend"] = {
        "trend_on": stats(A.filter(pl.col("trend_ok")), "A 主线核心·趋势成立"),
        "trend_off": stats(A.filter(~pl.col("trend_ok").fill_null(False)), "A 主线核心·趋势不成立"),
    }
    res["B_with_trend"] = stats(B.filter(pl.col("trend_ok")), "B 主线非核心·趋势成立")

    # ---- 核心按流通市值分层（回答「中军到底该多大」） ----
    res["A_by_fcap"] = {}
    for lo, hi, nm in ((80, 200, "80-200亿"), (200, 500, "200-500亿"),
                       (500, 1000, "500-1000亿"), (1000, 9e7, ">1000亿")):
        s2 = A.filter((pl.col("fcap") >= lo * 1e8) & (pl.col("fcap") < hi * 1e8))
        res["A_by_fcap"][nm] = stats(s2, nm)

    # ---- 首次成为主线（战法说的「启动」） ----
    first = main_th.with_columns(pl.col("date").alias("d")) \
                   .sort(["concept", "d"]) \
                   .with_columns(pl.col("d").shift(1).over("concept").alias("prev_d"))
    # 概念首次出现，或距上次主线 ≥10 个自然日（视为新一轮启动）
    first = first.filter(pl.col("prev_d").is_null() |
                         ((pl.col("d") - pl.col("prev_d")).dt.total_days() >= 10))
    fk = A_keys.join(first.select(["date", "concept"]), on=["date", "concept"], how="inner") \
                .select(["symbol", "date"]).unique()
    A_first = A.join(fk, on=["symbol", "date"], how="inner")
    res["A_first_only"] = stats(A_first, "A 主线核心·首次启动")

    # ---- 分成交额档（战法的生命周期） ----
    res["A_by_amount"] = {}
    for lo, hi, nm in ((20, 30, "20-30亿"), (30, 50, "30-50亿"),
                       (50, 120, "50-120亿"), (120, 9e12, ">120亿")):
        s = A.filter((pl.col("amount") >= lo * 1e8) & (pl.col("amount") < hi * 1e8))
        res["A_by_amount"][nm] = stats(s, nm)

    # ---- 分离两个因素 ----
    res["diffs"] = {}
    for h in (5, 20):
        def m(x):
            v = x[f"exc{h}"].drop_nulls()
            return float(v.mean()) * 1e4 if v.len() else None
        res["diffs"][f"h{h}"] = {
            "core_minus_noncore_bp": round(m(A) - m(B), 1) if m(A) is not None and m(B) is not None else None,
            "main_minus_offmain_bp": round(m(A) - m(off_main), 1) if m(A) is not None and m(off_main) is not None else None,
            "both_t": {"A_vs_B": monthly_diff(A, B, f"exc{h}"),
                       "A_vs_C": monthly_diff(A, off_main, f"exc{h}")},
        }

    # ---- 分年/分月 ----
    res["A_by_month"] = {}
    for mo, g in A.with_columns(pl.col("date").dt.truncate("1mo").alias("mo")).group_by("mo"):
        e = g["exc20"].drop_nulls()
        res["A_by_month"][str(mo[0])[:7]] = {
            "n": g.height,
            "exc20_bp": round(float(e.mean()) * 1e4, 1) if e.len() else None,
            "med_bp": round(float(np.median(e.to_numpy())) * 1e4, 1) if e.len() else None,
            "win": round(float((e > 0).mean()) * 100, 1) if e.len() else None,
        }

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    print(f"\n{time.time()-t0:.0f}s -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
