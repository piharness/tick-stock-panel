"""成长-at-低位筛选的历史回放（外部验证，只读；不改页面/服务）。

问题：`/low-position` 的池子里，叠加「成长质量门槛」是否比池子本身更好？
以及「历史价格分位低（pct3y 低）」这个条件对成长股是加分还是减分？

口径（尽量与本仓既有预注册脚本一致）：
- 五态机：与 `scripts/low_position_baseline.py` 相同——复权价、θ=25%、band=10%、
  窗口从 2023-10 起、历史 ≥500 日；`_seg_key` 取 dt_ready/bf_early/bf_ready。
- 样本：2023-10-09 起的市场日历，每 5 个交易日一个截面；要求 t+60 交易日存在。
- 基础条件：当日成交额 ≥1 亿、当日非涨停、历史 ST 不在册（`_st_hist`）。
- 成长质量闸门：TTM 净利>0、TTM 经营现金流>0、权益>0、最新已知年报净利>0；
  TTM 营收同比 ≥15%、TTM 净利同比 ≥15%；最近两个已知年报营收同比均 >0 且
  两年营收 CAGR ≥10%；ROE(TTM) ≥10%；OCF/净利 ≥0.7；资产负债率 ≤65%；
  毛利率同比降幅 ≤3pp；PE_TTM ∈ (0,50]；pct3y ≤30%（分组对比时单独拆开）。
- 财务只用 t 日及以前已知（法定披露截止日 known_date），与
  `docs/low-position-quality-value-prereg-20261217.md` 同口径。
- 收益：t 日复权收盘 → t+60 交易日复权收盘；超额 = 个股收益 − 同日等权市场
  （`stock_state_history.ew_ret` 同源累乘，与 low_position_baseline 相同）；
  另报扣 0.20% 往返成本后的净超额。

用法：
    backend/.venv/Scripts/python.exe analysis/_growth_at_low_replay.py
产出：`analysis/_growth_at_low_replay_result.json`
"""
from __future__ import annotations

import json
import math
import sys
import time
from datetime import date
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from analysis.build_stock_state_history import MIN_DAYS, THRESHOLD  # noqa: E402
from app.services import low_position_value as lpv  # noqa: E402
from app.services.market_lifecycle import FORMING_BAND_K, Lifecycle  # noqa: E402
from app.services.stock_state import _seg_key  # noqa: E402
from scripts.low_position_baseline import _gap  # noqa: E402

DATA = ROOT / "data"
OUT = ROOT / "analysis" / "_growth_at_low_replay_result.json"
STAGES = ("dt_ready", "bf_early", "bf_ready")
H = 60
SAMPLE_EVERY = 5
BAND = FORMING_BAND_K * THRESHOLD


# ---------------------------------------------------------------- loaders
def load_prices(start: str = "2023-10") -> pl.DataFrame:
    """kline_daily 复权：close × 累积 ex_factor；保留 raw_close(不复权) 与 amount。"""
    dirs = [
        d for d in sorted((DATA / "kline_daily").glob("date=*"))
        if d.name.split("=", 1)[1] >= start
    ]
    files = [str(d / "*.parquet") for d in dirs]
    k = (
        pl.scan_parquet(files, extra_columns="ignore")
        .select(["symbol", "date", "close", "amount"])
        .sort("date")
        .unique(subset=["symbol", "date"], keep="first")
        .collect()
    )
    adj = pl.read_parquet(
        DATA / "adj_factor" / "all.parquet",
        columns=["symbol", "trade_date", "ex_factor"],
    ).rename({"trade_date": "date"})
    k = (
        k.join(adj, on=["symbol", "date"], how="left")
        .with_columns(pl.col("ex_factor").fill_null(1.0))
        .sort(["symbol", "date"])
        .with_columns(pl.col("ex_factor").cum_prod().over("symbol").alias("cumf"))
        .with_columns((pl.col("close") * pl.col("cumf")).alias("adj_close"))
        .with_columns(pl.col("close").alias("raw_close"))
        .filter(pl.col("adj_close") > 0)
    )
    return k.select(["symbol", "date", "raw_close", "adj_close", "amount", "cumf"])


def load_pct3y() -> pl.DataFrame:
    """近 750 交易日复权收盘分位（0=窗口最低）。价格从 2020 起，与五态窗口独立。"""
    dirs = [
        d for d in sorted((DATA / "kline_daily").glob("date=*"))
        if d.name.split("=", 1)[1] >= "2020-01"
    ]
    files = [str(d / "*.parquet") for d in dirs]
    k = (
        pl.scan_parquet(files, extra_columns="ignore")
        .select(["symbol", "date", "close"])
        .sort("date")
        .unique(subset=["symbol", "date"], keep="first")
        .collect()
    )
    adj = pl.read_parquet(
        DATA / "adj_factor" / "all.parquet",
        columns=["symbol", "trade_date", "ex_factor"],
    ).rename({"trade_date": "date"})
    k = (
        k.join(adj, on=["symbol", "date"], how="left")
        .with_columns(pl.col("ex_factor").fill_null(1.0))
        .sort(["symbol", "date"])
        .with_columns(pl.col("ex_factor").cum_prod().over("symbol").alias("cumf"))
        .with_columns((pl.col("close") * pl.col("cumf")).alias("adj_close"))
        .filter(pl.col("adj_close") > 0)
        .sort(["symbol", "date"])
    )
    k = k.with_columns([
        pl.col("adj_close").rolling_rank(750, min_samples=500).over("symbol").alias("_r"),
        pl.col("adj_close").is_not_null().cast(pl.Int64)
        .rolling_sum(750, min_samples=1).over("symbol").alias("_n"),
    ]).with_columns(
        pl.when(pl.col("_n") >= 500)
        .then((pl.col("_r") - 1.0) / (pl.col("_n") - 1.0))
        .otherwise(None)
        .alias("pct3y")
    )
    return k.filter(pl.col("date") >= date(2023, 10, 1)).select(["symbol", "date", "pct3y"])


def load_limit_flags() -> pl.DataFrame:
    """近端（2023-10 起）enriched：成交额 + 连板数。"""
    dirs = sorted((DATA / "kline_daily_enriched").glob("date=*"))
    dirs = [d for d in dirs if d.name.split("=", 1)[1] >= "2023-10-01"]
    files = [str(d / "part.parquet") for d in dirs if (d / "part.parquet").is_file()]
    return (
        pl.scan_parquet(files)
        .select(["symbol", "date", "amount", "consecutive_limit_ups"])
        .collect()
        .with_columns(pl.col("symbol").str.to_uppercase())
        .unique(subset=["symbol", "date"], keep="first")
        .select([
            "symbol", "date",
            pl.col("amount").alias("amount_e"),
            pl.col("consecutive_limit_ups").fill_null(0).cast(pl.Int64).alias("boards"),
        ])
    )


def financial_tables() -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """扩展版 `low_position_value.load_statements`：加 TTM 净利同比、毛利率变化、年度增长。"""
    inc = pl.read_parquet(
        DATA / "financials" / "income" / "part.parquet",
        columns=["symbol", "period_end", "revenue", "operating_cost", "net_income_attributable"],
    )
    bal = pl.read_parquet(
        DATA / "financials" / "balance_sheet" / "part.parquet",
        columns=["symbol", "period_end", "total_assets", "total_liabilities", "total_equity"],
    )
    cf = pl.read_parquet(
        DATA / "financials" / "cash_flow" / "part.parquet",
        columns=["symbol", "period_end", "net_operating_cash_flow", "capex"],
    )

    def norm(df: pl.DataFrame) -> pl.DataFrame:
        return (
            df.with_columns([
                pl.col("period_end").str.to_date(),
                pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            ])
            .filter(pl.col("period_end") >= pl.date(2019, 1, 1))
            .with_columns([
                pl.col("period_end").dt.year().alias("year"),
                pl.col("period_end").dt.month().alias("month"),
            ])
            .filter(pl.col("month").is_in([3, 6, 9, 12]))
            .sort(["symbol", "period_end"])
            .unique(subset=["symbol", "period_end"], keep="last")
        )

    inc, bal, cf = norm(inc), norm(bal), norm(cf)
    keys = pl.concat([
        inc.select(["symbol", "period_end", "year", "month"]),
        cf.select(["symbol", "period_end", "year", "month"]),
        bal.select(["symbol", "period_end", "year", "month"]),
    ]).unique().sort(["symbol", "period_end"])
    df = (
        keys.join(inc, on=["symbol", "period_end", "year", "month"], how="left")
        .join(cf, on=["symbol", "period_end", "year", "month"], how="left")
        .join(bal, on=["symbol", "period_end", "year", "month"], how="left")
        .sort(["symbol", "year", "month"])
    )
    ann = df.filter(pl.col("month") == 12).select([
        "symbol", "year",
        pl.col("revenue").alias("a_rev"),
        pl.col("operating_cost").alias("a_opcost"),
        pl.col("net_income_attributable").alias("a_ni"),
        pl.col("net_operating_cash_flow").alias("a_ocf"),
        pl.col("capex").alias("a_capex"),
    ])
    prevq = df.select([
        "symbol", "year", "month",
        pl.col("revenue").alias("p_rev"),
        pl.col("operating_cost").alias("p_opcost"),
        pl.col("net_income_attributable").alias("p_ni"),
        pl.col("net_operating_cash_flow").alias("p_ocf"),
        pl.col("capex").alias("p_capex"),
    ]).with_columns((pl.col("year") + 1).alias("year"))
    df = (
        df.join(ann.with_columns((pl.col("year") + 1).alias("year")), on=["symbol", "year"], how="left")
        .join(prevq, on=["symbol", "year", "month"], how="left")
    )

    def ttm(val: str, a: str, p: str) -> pl.Expr:
        return (
            pl.when(pl.col("month") == 12).then(pl.col(val))
            .otherwise(pl.col(val) + pl.col(a) - pl.col(p))
        )

    df = df.with_columns([
        ttm("revenue", "a_rev", "p_rev").alias("ttm_rev"),
        ttm("operating_cost", "a_opcost", "p_opcost").alias("ttm_opcost"),
        ttm("net_income_attributable", "a_ni", "p_ni").alias("ttm_ni"),
        ttm("net_operating_cash_flow", "a_ocf", "p_ocf").alias("ttm_ocf"),
        ttm("capex", "a_capex", "p_capex").alias("ttm_capex"),
    ])
    prior = df.select([
        "symbol", "year", "month",
        pl.col("ttm_rev").alias("prev_ttm_rev"),
        pl.col("ttm_opcost").alias("prev_ttm_opcost"),
        pl.col("ttm_ni").alias("prev_ttm_ni"),
    ]).with_columns((pl.col("year") + 1).alias("year"))
    df = df.join(prior, on=["symbol", "year", "month"], how="left")
    df = df.with_columns(
        pl.when(pl.col("month") == 3).then(pl.date(pl.col("year"), 4, 30))
        .when(pl.col("month") == 6).then(pl.date(pl.col("year"), 8, 31))
        .when(pl.col("month") == 9).then(pl.date(pl.col("year"), 10, 31))
        .otherwise(pl.date(pl.col("year") + 1, 4, 30)).alias("known_date")
    ).with_columns([
        pl.when((pl.col("prev_ttm_rev") > 0))
        .then(pl.col("ttm_rev") / pl.col("prev_ttm_rev") - 1.0).otherwise(None).alias("rev_yoy"),
        pl.when((pl.col("prev_ttm_ni") > 0))
        .then(pl.col("ttm_ni") / pl.col("prev_ttm_ni") - 1.0).otherwise(None).alias("ni_yoy"),
        pl.when(pl.col("total_equity") > 0)
        .then(pl.col("ttm_ni") / pl.col("total_equity")).otherwise(None).alias("roe"),
        pl.when(pl.col("ttm_ni") > 0)
        .then(pl.col("ttm_ocf") / pl.col("ttm_ni")).otherwise(None).alias("ocf_ni"),
        pl.when(pl.col("total_assets") > 0)
        .then(pl.col("total_liabilities") / pl.col("total_assets")).otherwise(None).alias("debt"),
    ]).with_columns([
        pl.when((pl.col("ttm_rev") > 0) & (pl.col("ttm_opcost").is_not_null()))
        .then((pl.col("ttm_rev") - pl.col("ttm_opcost")) / pl.col("ttm_rev")).otherwise(None).alias("gm"),
        pl.when((pl.col("prev_ttm_rev") > 0) & (pl.col("prev_ttm_opcost").is_not_null()))
        .then((pl.col("prev_ttm_rev") - pl.col("prev_ttm_opcost")) / pl.col("prev_ttm_rev"))
        .otherwise(None).alias("gm_prev"),
    ]).with_columns((pl.col("gm") - pl.col("gm_prev")).alias("gm_delta"))

    fund = (
        df.sort(["symbol", "known_date", "period_end"])
        .unique(subset=["symbol", "known_date"], keep="last")
        .select([
            "symbol", "known_date", "ttm_rev", "ttm_ni", "ttm_ocf", "total_assets",
            "total_liabilities", "total_equity", "roe", "gm", "gm_delta", "ocf_ni",
            "debt", "rev_yoy", "ni_yoy",
        ])
        .sort(["symbol", "known_date"])
    )

    a = df.filter(pl.col("month") == 12).sort(["symbol", "year"]).with_columns([
        pl.col("revenue").alias("ann_rev"),
        pl.col("net_income_attributable").alias("ann_ni"),
    ]).with_columns([
        (pl.col("ann_rev") / pl.col("ann_rev").shift(1).over("symbol") - 1.0).alias("ann_rev_yoy"),
        (pl.col("ann_rev").shift(1).over("symbol") / pl.col("ann_rev").shift(2).over("symbol") - 1.0)
        .alias("ann_rev_yoy_prev"),
        pl.when((pl.col("ann_rev") > 0) & (pl.col("ann_rev").shift(2).over("symbol") > 0))
        .then((pl.col("ann_rev") / pl.col("ann_rev").shift(2).over("symbol")) ** 0.5 - 1.0)
        .otherwise(None).alias("ann_rev_cagr2"),
    ]).with_columns(
        pl.date(pl.col("year") + 1, 4, 30).alias("known_date")
    ).select([
        "symbol", "known_date", "year", "ann_rev", "ann_ni", "ann_rev_yoy",
        "ann_rev_yoy_prev", "ann_rev_cagr2",
    ]).sort(["symbol", "known_date"])

    shares = lpv.load_shares(DATA).select(["symbol", "period_end", "total_shares"]).sort(["symbol", "period_end"])
    return fund, a, shares


# ---------------------------------------------------------------- main
def main() -> None:
    t0 = time.time()
    hist = pl.read_parquet(DATA / "stock_state_history.parquet").select(["date", "ew_ret"]).sort("date")
    all_dates = hist["date"].to_list()
    n = len(all_dates)
    di_map = {d: i for i, d in enumerate(all_dates)}
    ew_map = {r["date"]: (r["ew_ret"] if r["ew_ret"] is not None else 0.0) for r in hist.iter_rows(named=True)}
    mkt_log = np.zeros(n + 1)
    for i, d in enumerate(all_dates):
        mkt_log[i + 1] = mkt_log[i] + math.log1p(ew_map.get(d, 0.0))

    # 评估截面：从第 0 天起每 5 个交易日，要求 t+60 存在
    eval_idx = list(range(0, n - H, SAMPLE_EVERY))
    eval_dates = [all_dates[i] for i in eval_idx]
    eval_set = set(eval_dates)
    fwd_date = {all_dates[i]: all_dates[i + H] for i in eval_idx}
    mkt_fwd = {all_dates[i]: math.expm1(mkt_log[i + H + 1] - mkt_log[i + 1]) for i in eval_idx}
    print(f"eval dates {eval_dates[0]}..{eval_dates[-1]} n={len(eval_dates)}")

    k = load_prices("2023-10")
    print("prices", k.height, "symbols", k["symbol"].n_unique(), f"{time.time()-t0:.1f}s")
    flags = load_limit_flags()
    pct = load_pct3y()
    fund, ann, shares = financial_tables()
    st_hist = lpv.load_st_days(DATA)
    print("loaded refs", f"{time.time()-t0:.1f}s")

    rows: list[dict] = []
    done = 0
    for sub in k.partition_by("symbol", as_dict=False):
        if sub.height < MIN_DAYS:
            continue
        sub = sub.sort("date")
        sym = sub["symbol"][0]
        dates = sub["date"].to_list()
        closes = sub["adj_close"].to_list()
        try:
            lc = Lifecycle(
                sym,
                sub.select(["date", pl.col("adj_close").alias("close")]),
                THRESHOLD,
                with_stats=False,
            )
            pts = lc.points
        except (ValueError, IndexError):
            continue
        hi = pl.Series(closes).rolling_max(250, min_samples=60).to_list()
        done += 1
        for i, d in enumerate(dates):
            if d not in eval_set:
                continue
            p = pts[i]
            st = p.state
            if st not in ("downtrend", "bottom_forming"):
                continue
            gap = _gap(
                st, closes[i], p.low_px, p.high_px,
                lc.band_up, lc.theta_up, lc.band_dn, lc.theta_dn,
            )
            seg = _seg_key(st, gap)
            if seg not in STAGES:
                continue
            dd = closes[i] / hi[i] - 1.0 if hi[i] else None
            rows.append({
                "symbol": sym, "date": d, "stage": seg, "state": st,
                "gap_pp": gap, "dd250": dd,
                "raw_close": sub["raw_close"][i], "adj_close": closes[i],
                "fwd_date": fwd_date[d],
                "mkt_fwd": mkt_fwd[d],
            })
    panel = pl.DataFrame(rows)
    print(f"state rows {panel.height} symbols={done} {time.time()-t0:.1f}s")

    panel = (
        panel.join(flags, on=["symbol", "date"], how="left")
        .join(pct, on=["symbol", "date"], how="left")
        .join(st_hist.with_columns(pl.lit(True).alias("_st")), on=["symbol", "date"], how="left")
        .sort(["symbol", "date"])
    )
    panel = panel.join_asof(
        fund.sort(["symbol", "known_date"]), left_on="date", right_on="known_date",
        by="symbol", strategy="backward",
    ).join_asof(
        ann.sort(["symbol", "known_date"]), left_on="date", right_on="known_date",
        by="symbol", strategy="backward",
    ).join_asof(
        shares.sort(["symbol", "period_end"]), left_on="date", right_on="period_end",
        by="symbol", strategy="backward",
    )

    # 未来复权收盘
    kf = k.select(["symbol", pl.col("date").alias("fwd_date"), pl.col("adj_close").alias("fwd_close")])
    panel = panel.join(kf, on=["symbol", "fwd_date"], how="left")
    panel = panel.with_columns([
        pl.when((pl.col("total_shares") > 0) & (pl.col("raw_close") > 0))
        .then(pl.col("raw_close") * pl.col("total_shares")).otherwise(None).alias("mcap"),
    ]).with_columns([
        pl.when((pl.col("mcap") > 0) & (pl.col("ttm_ni") > 0))
        .then(pl.col("mcap") / pl.col("ttm_ni")).otherwise(None).alias("pe_ttm"),
        (pl.col("fwd_close") / pl.col("adj_close") - 1.0).alias("fwd"),
    ]).with_columns(
        (pl.col("fwd") - pl.col("mkt_fwd")).alias("exc")
    )

    base = panel.filter(
        (pl.col("amount_e") >= 1e8)
        & (pl.col("boards") == 0)
        & (~pl.col("_st").fill_null(False))
        & pl.col("fwd").is_not_null()
    )
    print(f"base sample {base.height}")

    profit = (pl.col("ttm_ni") > 0) & (pl.col("ttm_ocf") > 0) & (pl.col("total_equity") > 0) & (pl.col("ann_ni") > 0)
    growth = (
        profit
        & (pl.col("rev_yoy") >= 0.15)
        & (pl.col("ni_yoy") >= 0.15)
        & (pl.col("ann_rev_cagr2") >= 0.10)
        & (pl.col("ann_rev_yoy") > 0)
        & (pl.col("ann_rev_yoy_prev") > 0)
        & (pl.col("roe") >= 0.10)
        & (pl.col("ocf_ni") >= 0.7)
        & (pl.col("debt") <= 0.65)
        & (pl.col("gm_delta") >= -0.03)
        & (pl.col("pe_ttm") > 0)
        & (pl.col("pe_ttm") <= 50)
    )

    def stat(d: pl.DataFrame) -> dict:
        if d.height == 0:
            return {"n": 0}
        f = d["fwd"].to_numpy()
        e = d["exc"].to_numpy()
        return {
            "n": int(d.height),
            "n_dates": int(d["date"].n_unique()),
            "fwd_median": round(float(np.median(f)), 4),
            "fwd_mean": round(float(f.mean()), 4),
            "fwd_win": round(float((f > 0).mean()), 3),
            "exc_median": round(float(np.median(e)), 4),
            "exc_mean": round(float(e.mean()), 4),
            "exc_win": round(float((e > 0).mean()), 3),
            "net_exc_median": round(float(np.median(e) - 0.002), 4),
            "net_exc_mean": round(float(e.mean() - 0.002), 4),
        }

    def by_year(d: pl.DataFrame) -> dict:
        return {
            str(y): stat(d.filter(pl.col("date").dt.year() == y))
            for y in sorted(d["date"].dt.year().unique().to_list())
        }

    variants = {
        "base_pool": base,
        "growth_fund": base.filter(growth),
        "growth_fund_low30": base.filter(growth & (pl.col("pct3y") <= 0.30)),
        "growth_fund_low50": base.filter(growth & (pl.col("pct3y") <= 0.50)),
        "growth_fund_high": base.filter(growth & (pl.col("pct3y") > 0.50)),
    }
    def matched(sub: pl.DataFrame, ref: pl.DataFrame) -> dict:
        """同日期配对：子组与参照组在同一截面的 60 日超额中位差（控制日期构成）。"""
        a = sub.group_by("date").agg(pl.col("exc").median().alias("a"))
        b = ref.group_by("date").agg(pl.col("exc").median().alias("b"))
        j = a.join(b, on="date", how="inner").drop_nulls()
        if j.height == 0:
            return {"n_dates": 0}
        d = (j["a"] - j["b"]).to_numpy()
        return {
            "n_dates": int(j.height),
            "mean_diff": round(float(d.mean()), 4),
            "median_diff": round(float(np.median(d)), 4),
            "dates_better": round(float((d > 0).mean()), 3),
        }

    out = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "window": {
            "eval_start": str(eval_dates[0]), "eval_end": str(eval_dates[-1]),
            "sample_every": SAMPLE_EVERY, "horizon": H,
            "theta": THRESHOLD, "band": BAND, "min_days": MIN_DAYS,
            "symbols_replayed": done, "n_dates": len(eval_dates),
            "elapsed_s": round(time.time() - t0, 1),
        },
        "gates": "见脚本 docstring；pct3y 分组单独比较",
        "variants": {
            k_: {"overall": stat(v), "by_year": by_year(v)} for k_, v in variants.items()
        },
        "matched_vs_base": {
            k_: matched(v, variants["base_pool"]) for k_, v in variants.items() if k_ != "base_pool"
        },
        "matched_low30_vs_high": matched(
            variants["growth_fund_low30"], variants["growth_fund_high"]
        ),
        "caveats": [
            "每 5 个交易日抽样，样本高度重叠；描述性统计，不是独立样本显著性检验。",
            "五态窗口从 2023-10 起（与页面/既有基线一致），前段状态热身不足。",
            "退市股缺失 + 历史 ST 只覆盖 334 只 ⇒ 幸存者偏差，正向结果会被高估。",
            "2023-10→2026-09 只有一轮行情，不能当样本外长期结论。",
            "未扣交易成本的主指标为毛超额；净超额按 0.20% 往返估计。",
        ],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote", OUT)
    base.select([
        "symbol", "date", "stage", "gap_pp", "dd250", "pct3y", "amount_e", "boards",
        "ttm_ni", "ttm_ocf", "total_equity", "ann_ni", "rev_yoy", "ni_yoy",
        "ann_rev_cagr2", "ann_rev_yoy", "ann_rev_yoy_prev", "roe", "ocf_ni",
        "debt", "gm_delta", "pe_ttm", "fwd", "exc",
    ]).write_parquet(OUT.with_suffix(".parquet"))
    for k_, v in variants.items():
        s = v["overall"] if False else out["variants"][k_]["overall"]
        print(k_, json.dumps(s, ensure_ascii=False))


if __name__ == "__main__":
    main()
