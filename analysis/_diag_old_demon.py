"""低位「老妖股 / 老龙头」：point-in-time 妖性 × 沉寂时长 × 重新点火 → 未来超额。

用户问题：低价的「老妖股 / 老龙头」呢？（例：常山北明——2015 妖过、2024 又妖、2026 腰斩到
10 元后重新启动）

与既有研究的边界：
  - 龙回头（dragon-comeback）= 龙头**刚见顶**就接（k=1/3/5/10 日），已证伪负。
  - 低位妖股（low-position-dragon）= 低位涨停后 20 日，已证伪负（超跌反抽）。
  本检验问的是**第三种东西**：「曾经妖过（有股性记忆）→ 沉寂 ≥ 半年 → 重新点火」，
  赌的是「辨识度 / 筹码记忆 / 散户记得它」，不是「刚见顶反抽」，也不是「低位超跌反抽」。

v2 修订（2026-12-05）：v1 用 `consecutive_limit_ups.max()`（全历史最大值）判妖性 —— 那是
**前视偏差**（2013 年就知道该股 2024 年会妖）。本版全部改成 point-in-time：
  - 妖性 = 60 日涨幅 ≥ 100%（翻倍），只看当日及以前；
  - 「上次妖」= 最近一次 r60 ≥ 100% 的日期，forward_fill；
  - 「沉寂」= 距上次妖的日历日数。

口径：
  - 收益 exc5/10/20 来自 stock_dip_panel：T 日收盘可知 → T+1 收盘买 → +5/10/20 日卖，去全市场等权。
  - 「重新点火」= 当日涨幅 ≥ 9.5% 且过去 60 交易日无 ≥9.5% 的日子。
  - 低价 = raw_close（名义价，散户看到的价格）。
  - 追高 k 日 = 取 T+k 那一行的 exc（T+k 收盘可知，T+k+1 买），直接回答「已经涨了 k 天还能不能追」。
"""
from __future__ import annotations

import json
import sys
import time
from datetime import date
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "analysis/_diag_old_demon_result.json"
PANEL = ROOT / "data/.scratch/stock_dip_panel.parquet"

SINCE_BUCKETS = ["never", "young<180", "180-360", "360-720", "old720+"]
KS = [0, 1, 2, 3, 5, 8]


def load_kline() -> pl.DataFrame:
    files = [f for f in sorted((ROOT / "data/kline_daily_enriched").glob("date=*/part.parquet"))
             if f.parent.name.split("date=")[1] >= "2012-01-01"]
    parts = [pl.read_parquet(f).select(
        ["symbol", "date", "raw_close", "close", "amount", "turnover_rate"]) for f in files]
    return pl.concat(parts).sort(["symbol", "date"])


def build_features(kl: pl.DataFrame, mode: str = "r60") -> pl.DataFrame:
    kl = kl.with_columns([
        (pl.col("close") / pl.col("close").shift(60).over("symbol") - 1).alias("r60"),
        (pl.col("close") / pl.col("close").shift(1).over("symbol") - 1).alias("ret1"),
        pl.col("raw_close").cum_max().over("symbol").alias("hist_hi_raw"),
    ])
    kl = kl.with_columns((pl.col("ret1") >= 0.095).fill_null(False).alias("limit"))
    if mode == "r60":
        beast_expr = (pl.col("r60") >= 1.0).fill_null(False)
    else:  # boards: 近 3 日全涨停 ≈ 3 连板
        beast_expr = (pl.col("limit").cast(pl.Int32)
                      .rolling_sum(3, min_samples=1).over("symbol") >= 3)
    kl = kl.with_columns(beast_expr.alias("beast"))
    kl = kl.with_columns([
        pl.when(pl.col("beast")).then(pl.col("date")).otherwise(None).alias("beast_d"),
        pl.col("r60").rolling_max(1500, min_samples=1).over("symbol").alias("peak_r60"),
        pl.col("limit").shift(1).over("symbol").alias("limit_l1"),
        pl.col("limit").shift(1).over("symbol").rolling_sum(60, min_samples=1)
        .over("symbol").fill_null(0).alias("lim60"),
    ])
    kl = kl.with_columns([
        pl.col("beast_d").forward_fill().over("symbol").alias("last_beast"),
        pl.col("peak_r60").forward_fill().over("symbol").alias("last_beast_str"),
    ])
    kl = kl.with_columns([
        (pl.col("date") - pl.col("last_beast")).dt.total_days().alias("since_d"),
        (pl.col("raw_close") / pl.col("hist_hi_raw") - 1).alias("dd_hist"),
    ])
    kl = kl.with_columns([
        pl.when(pl.col("since_d").is_null()).then(pl.lit("never"))
        .when(pl.col("since_d") < 180).then(pl.lit("young<180"))
        .when(pl.col("since_d") < 360).then(pl.lit("180-360"))
        .when(pl.col("since_d") < 720).then(pl.lit("360-720"))
        .otherwise(pl.lit("old720+")).alias("since_b"),
        pl.when(pl.col("raw_close") < 5).then(pl.lit("lt5"))
        .when(pl.col("raw_close") <= 15).then(pl.lit("5-15"))
        .otherwise(pl.lit("gt15")).alias("price_b"),
        pl.when(pl.col("last_beast_str") >= 3.0).then(pl.lit("big3x"))
        .when(pl.col("last_beast_str") >= 2.0).then(pl.lit("mid2-3x"))
        .when(pl.col("last_beast_str") >= 1.0).then(pl.lit("small1-2x"))
        .otherwise(pl.lit("none")).alias("strength_b"),
        (pl.col("limit") & (pl.col("lim60") == 0)).alias("fire"),
    ])
    return kl


def tstat(v) -> float | None:
    import numpy as np
    a = np.asarray([x for x in v if x == x and x is not None], dtype=float)
    if len(a) < 3 or a.std(ddof=1) == 0:
        return None
    return round(float(a.mean() / (a.std(ddof=1) / len(a) ** 0.5)), 3)


def _wmean(v, lo=0.01, hi=0.99):
    import numpy as np
    a = np.asarray([x for x in v if x == x and x is not None], dtype=float)
    if len(a) < 10:
        return None
    q0, q1 = np.quantile(a, [lo, hi])
    return float(a.clip(q0, q1).mean())


def summarize(sub: pl.DataFrame, tag: str) -> dict:
    d = {"n": sub.height, "n_symbols": sub["symbol"].n_unique()}
    for h in (5, 10, 20):
        e = sub[f"exc{h}"].drop_nulls()
        f = sub[f"fwd{h}"].drop_nulls()
        d[f"exc{h}_bp"] = round(e.mean() * 1e4, 1) if e.len() else None
        d[f"fwd{h}_pct"] = round(f.mean() * 100, 2) if f.len() else None
        d[f"exc{h}_med_bp"] = round(e.median() * 1e4, 1) if e.len() else None
        d[f"win{h}_pct"] = round((e > 0).mean() * 100, 1) if e.len() else None
        if e.len() >= 20:
            import numpy as np
            arr = e.to_numpy()
            q0, q1 = np.quantile(arr, [0.01, 0.99])
            d[f"exc{h}_w_bp"] = round(float(arr.clip(q0, q1).mean()) * 1e4, 1)
            d[f"exc{h}_p10_bp"] = round(float(np.quantile(arr, 0.10)) * 1e4, 1)
            d[f"exc{h}_p90_bp"] = round(float(np.quantile(arr, 0.90)) * 1e4, 1)
            d[f"exc{h}_max_bp"] = round(float(np.max(arr)) * 1e4, 1)
    d["med_fcap_yi"] = round(sub["fcap20"].median() / 1e8, 1) if "fcap20" in sub.columns else None
    d["med_price"] = round(sub["raw_close"].median(), 2)
    d["tag"] = tag
    return d


def run_all(df: pl.DataFrame, tag: str) -> dict:
    res: dict = {}
    res["meta"] = {"mode": tag, "rows": df.height, "symbols": df["symbol"].n_unique(),
                   "date_min": str(df["date"].min()), "date_max": str(df["date"].max())}

    res["A_since_x_fire"] = {}
    for s_ in SINCE_BUCKETS:
        for fire in (True, False):
            sub = df.filter((pl.col("since_b") == s_) & (pl.col("fire") == fire))
            if s_ == "never":
                sub = sub.filter(pl.col("days_listed") >= 250)
            res["A_since_x_fire"][f"{s_}|{'fire' if fire else 'quiet'}"] = summarize(sub, "")

    old = df.filter(pl.col("since_b").is_in(["180-360", "360-720", "old720+"]))
    res["B_price_x_oldfire"] = {}
    for p_ in ("lt5", "5-15", "gt15"):
        res["B_price_x_oldfire"][p_] = summarize(old.filter((pl.col("price_b") == p_) & pl.col("fire")), "")
    res["B_price_x_oldquiet"] = {}
    for p_ in ("lt5", "5-15", "gt15"):
        res["B_price_x_oldquiet"][p_] = summarize(old.filter((pl.col("price_b") == p_) & (~pl.col("fire"))), "")

    res["C_strength_x_oldfire"] = {}
    for st in ("small1-2x", "mid2-3x", "big3x"):
        res["C_strength_x_oldfire"][st] = summarize(old.filter((pl.col("strength_b") == st) & pl.col("fire")), "")

    nf = df.filter((pl.col("since_b") == "never") & pl.col("fire") & (pl.col("days_listed") >= 250))
    res["D_fire_compare"] = {
        "old_beast_fire": summarize(old.filter(pl.col("fire")), "老妖(沉寂≥180日)点火"),
        "never_fire": summarize(nf, "从未妖过·点火(上市≥250日)"),
        "young_fire": summarize(df.filter((pl.col("since_b") == "young<180") & pl.col("fire")),
                                "年轻妖(见顶<180日)点火"),
    }
    res["D_fire_compare"]["never_fire_WITH_newlist"] = summarize(
        df.filter((pl.col("since_b") == "never") & pl.col("fire")), "从未妖过·点火(含上市<250日次新)")
    a = old.filter(pl.col("fire"))["exc20"].drop_nulls()
    b = nf["exc20"].drop_nulls()
    res["D_fire_compare"]["diff_old_minus_never_bp"] = round((a.mean() - b.mean()) * 1e4, 1)

    # 追高 k 日
    d2 = df.sort(["symbol", "date"])
    idx = d2.select(["symbol", "date"]).with_columns(
        (pl.col("date").cum_count().over("symbol") - 1).alias("row_idx"))
    emap = d2.select(["symbol", "date", "close", "exc5", "exc10", "exc20",
                      "fwd5", "fwd10", "fwd20"]).join(idx, on=["symbol", "date"])
    ev = old.filter(pl.col("fire")).select(
        ["symbol", "date", "close", "price_b", "since_b", "strength_b", "dd_hist", "raw_close"]) \
        .join(idx, on=["symbol", "date"])
    lo = emap.select(["symbol", "row_idx", "close", "exc5", "exc10", "exc20",
                      "fwd5", "fwd10", "fwd20"])
    res["E_chase_by_k"] = {}
    for k in KS:
        m = lo.with_columns((pl.col("row_idx") - k).alias("row_idx")) \
              .rename({"exc5": "e5", "exc10": "e10", "exc20": "e20",
                       "fwd5": "f5", "fwd10": "f10", "fwd20": "f20"})
        j = ev.join(m, on=["symbol", "row_idx"], how="left")
        d = {"n": j.height}
        for h, e, f in ((5, "e5", "f5"), (10, "e10", "f10"), (20, "e20", "f20")):
            ee, ff = j[e].drop_nulls(), j[f].drop_nulls()
            d[f"exc{h}_bp"] = round(ee.mean() * 1e4, 1) if ee.len() else None
            d[f"fwd{h}_pct"] = round(ff.mean() * 100, 2) if ff.len() else None
            d[f"win{h}_pct"] = round((ee > 0).mean() * 100, 1) if ee.len() else None
        res["E_chase_by_k"][f"k{k}"] = d
    for p_ in ("lt5", "5-15"):
        m = lo.rename({"exc5": "e5", "exc10": "e10", "exc20": "e20"})
        j = ev.filter(pl.col("price_b") == p_).join(m, on=["symbol", "row_idx"], how="left")
        res["E_chase_by_k"][f"k0_{p_}"] = {
            "n": j.height,
            "exc5_bp": round(j["e5"].drop_nulls().mean() * 1e4, 1),
            "exc20_bp": round(j["e20"].drop_nulls().mean() * 1e4, 1),
            "win20_pct": round((j["e20"].drop_nulls() > 0).mean() * 100, 1),
        }

    # 追高细看：点火后第 5 日，按「T→T+5 累计涨幅」分档，看「已经涨多少」是否改变期望
    kk = 5
    mm = lo.with_columns((pl.col("row_idx") - kk).alias("row_idx")) \
           .rename({"close": "close_k", "exc20": "e20", "fwd20": "f20", "exc5": "e5"})
    j5 = ev.join(mm, on=["symbol", "row_idx"], how="left") \
          .with_columns((pl.col("close_k") / pl.col("close") - 1).alias("cum_ret")) \
          .filter(pl.col("cum_ret").is_not_null())
    res["J_chase_by_gain"] = {}
    for lo_g, hi_g, name in ((-9.9, 0.20, "已涨<20%"), (0.20, 0.50, "已涨20-50%"), (0.50, 9.9, "已涨>50%")):
        sub = j5.filter((pl.col("cum_ret") >= lo_g) & (pl.col("cum_ret") < hi_g))
        e = sub["e20"].drop_nulls()
        f = sub["f20"].drop_nulls()
        res["J_chase_by_gain"][name] = {
            "n": sub.height,
            "exc20_bp": round(e.mean() * 1e4, 1) if e.len() else None,
            "med_bp": round(e.median() * 1e4, 1) if e.len() else None,
            "win_pct": round((e > 0).mean() * 100, 1) if e.len() else None,
            "fwd20_pct": round(f.mean() * 100, 2) if f.len() else None,
        }

    def monthly(sub: pl.DataFrame) -> pl.DataFrame:
        return sub.with_columns(pl.col("date").dt.truncate("1mo").alias("mo")) \
                  .group_by("mo").agg(pl.col("exc20").mean().alias("m"), pl.len().alias("n"))
    ma = monthly(old.filter(pl.col("fire")))
    mb = monthly(nf)
    jj = ma.join(mb, on="mo", suffix="_b") \
           .filter((pl.col("n") >= 5) & (pl.col("n_b") >= 5)) \
           .with_columns((pl.col("m") - pl.col("m_b")).alias("diff"))
    v = jj["diff"].drop_nulls().drop_nans().to_numpy()
    va = ma.filter(pl.col("n") >= 5)["m"].drop_nulls().drop_nans().to_numpy()
    res["F_monthly"] = {
        "old_fire_vs_0_bp": round(float(va.mean()) * 1e4, 1) if len(va) else None,
        "old_fire_vs_0_t": tstat(va),
        "n_months_old": len(va),
        "old_minus_never_bp": round(float(v.mean()) * 1e4, 1) if len(v) else None,
        "old_minus_never_t": tstat(v),
        "n_months_pair": len(v),
        "n_pos": int((v > 0).sum()) if len(v) else None,
    }

    res["G_oos"] = {}
    for seg, (lo_d, hi_d) in {"2013-2018": (date(2013, 1, 1), date(2018, 12, 31)),
                              "2019-2026": (date(2019, 1, 1), date(2026, 12, 31))}.items():
        d = df.filter((pl.col("date") >= lo_d) & (pl.col("date") <= hi_d))
        o = d.filter(pl.col("since_b").is_in(["180-360", "360-720", "old720+"]))
        res["G_oos"][seg] = {
            "old_fire": summarize(o.filter(pl.col("fire")), ""),
            "never_fire": summarize(d.filter((pl.col("since_b") == "never") & pl.col("fire")
                                             & (pl.col("days_listed") >= 250)), ""),
            "old_quiet": summarize(o.filter(~pl.col("fire")), ""),
        }

    oldf = old.filter(pl.col("fire")).with_columns(pl.col("date").dt.year().alias("y"))
    res["I_by_year"] = {}
    for y, g in oldf.group_by("y"):
        e = g["exc20"].drop_nulls()
        res["I_by_year"][int(y[0])] = {
            "n": g.height,
            "exc20_bp": round(e.mean() * 1e4, 1) if e.len() else None,
            "med_bp": round(e.median() * 1e4, 1) if e.len() else None,
            "win_pct": round((e > 0).mean() * 100, 1) if e.len() else None,
        }
    return res


def main() -> int:
    t0 = time.time()
    print("loading kline ...", flush=True)
    kl = load_kline()
    print(f"  kline rows={kl.height}", flush=True)
    feat = {m: build_features(kl, m) for m in ("r60", "boards")}

    panel = pl.read_parquet(PANEL).select(
        ["symbol", "date", "exc5", "exc10", "exc20", "fwd5", "fwd10", "fwd20",
         "fcap20", "dd52", "ret20"])
    out: dict = {"primary_mode": "r60"}
    for mode, kf in feat.items():
        df = kf.join(panel, on=["symbol", "date"], how="inner").sort(["symbol", "date"])
        first_day = df.group_by("symbol").agg(pl.col("date").min().alias("first_day"))
        df = df.join(first_day, on="symbol", how="left").with_columns(
            (pl.col("date") - pl.col("first_day")).dt.total_days().alias("days_listed"))
        print(f"  [{mode}] joined rows={df.height}  ({time.time()-t0:.0f}s)", flush=True)
        out[mode] = run_all(df, mode)
        if mode == "r60":
            # 常山北明 case：用全量 kline（到最新交易日），不用 panel 截断版
            case = kf.filter(pl.col("symbol") == "000158.SZ").sort("date")
            bd = case.filter(pl.col("beast")).select(["date", "raw_close", "r60"])
            fires = case.filter(pl.col("fire")).select(
                ["date", "raw_close", "since_b", "price_b", "strength_b", "dd_hist"])
            last = case.tail(1).select(
                ["date", "raw_close", "since_b", "price_b", "strength_b", "dd_hist",
                 "last_beast", "since_d", "lim60", "fire"]).to_dicts()
            out["H_case_000158"] = {
                "last_row": last[0] if last else None,
                "beast_day_count": bd.height,
                "beast_segments": _segments(bd["date"].to_list()),
                "fire_events_recent": fires.tail(8).to_dicts(),
            }
        del df

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for m in ("r60", "boards"):
        print(f"--- {m} ---")
        print(json.dumps({k: out[m][k] for k in ("D_fire_compare", "F_monthly")},
                         ensure_ascii=False, indent=2, default=str))
    print(f"\n{time.time()-t0:.0f}s -> {OUT}")
    return 0


def _segments(dates: list) -> list:
    """把连续的 beast 日压成区间（用于看清「妖过几次」）。"""
    if not dates:
        return []
    out = []
    start = prev = dates[0]
    for d in dates[1:]:
        gap = (d - prev).days
        if gap > 10:
            out.append([str(start), str(prev)])
            start = d
        prev = d
    out.append([str(start), str(prev)])
    return out


if __name__ == "__main__":
    sys.exit(main())
