#!/usr/bin/env python
"""低位潜伏 · 好公司 × 好价格（质量 × 估值）预注册检验。

预注册：`docs/low-position-quality-value-prereg-20261217.md`
产出：`data/low_position/quality_value.json`（当前截面 + 历史 arm 统计 + 判据）。

用法（从 backend/ 目录运行）：
    .venv/Scripts/python.exe -m scripts.low_position_quality_value
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import date, datetime
from pathlib import Path

import numpy as np
import polars as pl

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from analysis.build_stock_state_history import MIN_DAYS, THRESHOLD  # noqa: E402
from app.services.market_lifecycle import Lifecycle  # noqa: E402
from app.services.stock_state import _seg_key  # noqa: E402
from scripts.low_position_baseline import SAMPLE_EVERY, _gap  # noqa: E402
from scripts.low_position_conditional import _is_st, _name_map  # noqa: E402

DEFAULT_DATA_DIR = _REPO_ROOT / "data"
STAGES = ("dt_ready", "bf_early", "bf_ready")
WINDOW_START = date(2023, 10, 9)
HISTORY_START = "2021-01"
HORIZONS = (20, 60, 120)
PRIMARY_H = 60
BASE_COST = 0.0020
COSTS = (0.0010, 0.0020, 0.0030)
MIN_INDUSTRY = 10
QUALITY_CUT = 0.70
VALUE_CUT = 0.70
BOOT_BLOCK = 12  # 12 个样本日 = 60 个交易日
BOOT_REPS = 1000
BOOT_SEED = 20261217
MIN_FUND_AGE = 540
BOOTSTRAP_ARMS = (
    ("pooled_low", "QV"),
    ("bf_early", "QV"),
    ("pooled_low", "core_V"),
    ("all_market", "QV"),
)


# ── 数据加载 ─────────────────────────────────────────────────────────────


def _load_prices(data_dir: Path) -> pl.DataFrame:
    """2021-01 起的复权开/收盘（adj_factor 累计）+ 250 日回撤，供预热、状态与执行收益。"""
    dirs = sorted(
        d for d in (data_dir / "kline_daily").glob("date=*")
        if d.name.split("=", 1)[1] >= HISTORY_START
    )
    if not dirs:
        raise SystemExit("kline_daily 没有可用的历史分区")
    files = [str(d / "*.parquet") for d in dirs]
    k = (
        pl.scan_parquet(files, extra_columns="ignore")
        .select(["symbol", "date", "open", "close", "amount"])
        .collect()
    )
    k = (
        k.with_columns([
            pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            pl.col("date").cast(pl.Date),
        ])
        .unique(subset=["symbol", "date"], keep="first")
        .sort(["symbol", "date"])
    )
    adj = (
        pl.read_parquet(
            data_dir / "adj_factor" / "all.parquet",
            columns=["symbol", "trade_date", "ex_factor"],
        )
        .rename({"trade_date": "date"})
        .with_columns([
            pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            pl.col("date").cast(pl.Date),
        ])
        .unique(subset=["symbol", "date"], keep="last")
    )
    k = (
        k.join(adj, on=["symbol", "date"], how="left")
        .with_columns(pl.col("ex_factor").fill_null(1.0))
        .sort(["symbol", "date"])
        .with_columns(pl.col("ex_factor").cum_prod().over("symbol").alias("cumf"))
        .with_columns([
            (pl.col("open") * pl.col("cumf")).alias("adj_open"),
            (pl.col("close") * pl.col("cumf")).alias("adj_close"),
        ])
        .filter(pl.col("adj_close") > 0)
        .with_columns(
            pl.col("adj_close").rolling_max(250, min_samples=60).over("symbol").alias("_hi250")
        )
        .with_columns((pl.col("adj_close") / pl.col("_hi250") - 1.0).alias("dd250"))
        .drop("_hi250")
    )
    return k.select(["symbol", "date", "adj_open", "adj_close", "amount", "dd250"])


def _load_statements(data_dir: Path) -> tuple[pl.DataFrame, pl.DataFrame]:
    """季报累计值 → TTM；法定披露截止日 known_date；返回 (fund, annual)。"""
    inc = pl.read_parquet(
        data_dir / "financials" / "income" / "part.parquet",
        columns=["symbol", "period_end", "revenue", "operating_cost", "net_income_attributable"],
    )
    bal = pl.read_parquet(
        data_dir / "financials" / "balance_sheet" / "part.parquet",
        columns=["symbol", "period_end", "total_assets", "total_liabilities", "total_equity"],
    )
    cf = pl.read_parquet(
        data_dir / "financials" / "cash_flow" / "part.parquet",
        columns=["symbol", "period_end", "net_operating_cash_flow", "capex"],
    )

    def norm(df: pl.DataFrame) -> pl.DataFrame:
        return (
            df.with_columns([
                pl.col("period_end").str.to_date(),
                pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            ])
            .filter(pl.col("period_end") >= pl.date(2021, 1, 1))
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

    def ttm(val: str, annual: str, prev: str) -> pl.Expr:
        return (
            pl.when(pl.col("month") == 12).then(pl.col(val))
            .otherwise(pl.col(val) + pl.col(annual) - pl.col(prev))
        )

    df = df.with_columns([
        ttm("revenue", "a_rev", "p_rev").alias("ttm_rev"),
        ttm("operating_cost", "a_opcost", "p_opcost").alias("ttm_opcost"),
        ttm("net_income_attributable", "a_ni", "p_ni").alias("ttm_ni"),
        ttm("net_operating_cash_flow", "a_ocf", "p_ocf").alias("ttm_ocf"),
        ttm("capex", "a_capex", "p_capex").alias("ttm_capex"),
    ])
    prev_ttm = df.select([
        "symbol", "year", "month",
        pl.col("ttm_rev").alias("prev_ttm_rev"),
    ]).with_columns((pl.col("year") + 1).alias("year"))
    df = df.join(prev_ttm, on=["symbol", "year", "month"], how="left")
    df = df.with_columns(
        pl.when(pl.col("month") == 3).then(pl.date(pl.col("year"), 4, 30))
        .when(pl.col("month") == 6).then(pl.date(pl.col("year"), 8, 31))
        .when(pl.col("month") == 9).then(pl.date(pl.col("year"), 10, 31))
        .otherwise(pl.date(pl.col("year") + 1, 4, 30)).alias("known_date")
    ).with_columns([
        pl.when(pl.col("total_equity") > 0)
        .then(pl.col("ttm_ni") / pl.col("total_equity")).otherwise(None).alias("roe"),
        pl.when((pl.col("ttm_rev") > 0) & pl.col("ttm_opcost").is_not_null())
        .then((pl.col("ttm_rev") - pl.col("ttm_opcost")) / pl.col("ttm_rev")).otherwise(None).alias("gm"),
        pl.when(pl.col("ttm_ni") > 0)
        .then(pl.col("ttm_ocf") / pl.col("ttm_ni")).otherwise(None).alias("ocf_ni"),
        pl.when(pl.col("total_assets") > 0)
        .then(pl.col("total_liabilities") / pl.col("total_assets")).otherwise(None).alias("debt"),
        pl.when(pl.col("prev_ttm_rev") > 0)
        .then(pl.col("ttm_rev") / pl.col("prev_ttm_rev") - 1.0).otherwise(None).alias("rev_yoy"),
    ])
    fund = (
        df.sort(["symbol", "known_date", "period_end"])
        .unique(subset=["symbol", "known_date"], keep="last")
        .select([
            "symbol", "known_date", "ttm_rev", "ttm_opcost", "ttm_ni", "ttm_ocf",
            "ttm_capex", "total_assets", "total_liabilities", "total_equity",
            "roe", "gm", "ocf_ni", "debt", "rev_yoy",
        ])
        .sort(["symbol", "known_date"])
    )
    annual = (
        df.filter(pl.col("month") == 12)
        .select([
            "symbol", "known_date",
            pl.col("ttm_ni").alias("annual_ni"),
        ])
        .unique(subset=["symbol", "known_date"], keep="last")
        .sort(["symbol", "known_date"])
    )
    return fund, annual


def _load_shares(data_dir: Path) -> pl.DataFrame:
    s = pl.read_parquet(
        data_dir / "financials" / "shares" / "part.parquet",
        columns=["symbol", "period_end", "total_shares"],
    )
    s = (
        s.with_columns([
            pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            pl.col("period_end").cast(pl.Date),
        ])
        .filter((pl.col("total_shares") > 0) & pl.col("period_end").is_not_null())
        .sort(["symbol", "period_end"])
        .unique(subset=["symbol", "period_end"], keep="last")
        .sort(["symbol", "period_end"])
    )
    return s


def _load_industry_map(data_dir: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        hy = pl.read_parquet(data_dir / "ext_data" / "ext_hy_ths" / "part.parquet")
        for sym, ind in zip(hy["symbol"].to_list(), hy["所属同花顺行业"].to_list(), strict=False):
            if sym and ind:
                out[str(sym).upper()] = str(ind).split("-", 1)[0]
    except (OSError, pl.exceptions.PolarsError, KeyError):
        pass
    try:
        prog = pl.read_parquet(
            data_dir / "stock_state_progress.parquet", columns=["symbol", "ind"]
        )
        for sym, ind in zip(prog["symbol"].to_list(), prog["ind"].to_list(), strict=False):
            if sym and ind:
                out.setdefault(str(sym).upper(), str(ind))
    except (OSError, pl.exceptions.PolarsError, KeyError):
        pass
    return out


def _load_signal_meta(data_dir: Path, dates: list[date]) -> pl.DataFrame:
    files = [
        str(data_dir / "kline_daily_enriched" / f"date={d.isoformat()}" / "part.parquet")
        for d in dates
    ]
    files = [f for f in files if Path(f).is_file()]
    if not files:
        return pl.DataFrame()
    df = pl.scan_parquet(files).select([
        "symbol", "date", "raw_close", "amount", "consecutive_limit_ups",
    ]).collect()
    return (
        df.with_columns([
            pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            pl.col("date").cast(pl.Date),
            pl.col("consecutive_limit_ups").fill_null(0).cast(pl.Int64).alias("boards"),
        ])
        .select(["symbol", "date", "raw_close", "amount", "boards"])
        .unique(subset=["symbol", "date"], keep="first")
    )


def _load_st_days(data_dir: Path) -> pl.DataFrame:
    p = data_dir / "_st_hist" / "st_days.parquet"
    try:
        st = pl.read_parquet(p)
    except (OSError, pl.exceptions.PolarsError):
        return pl.DataFrame(schema={"symbol": pl.String, "date": pl.Date})
    if st.is_empty() or not {"symbol", "date"}.issubset(st.columns):
        return pl.DataFrame(schema={"symbol": pl.String, "date": pl.Date})
    return (
        st.select([
            pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            pl.col("date").cast(pl.Date),
        ])
        .unique()
    )


def _attach_reference(
    panel: pl.DataFrame,
    fund: pl.DataFrame,
    annual: pl.DataFrame,
    shares: pl.DataFrame,
    names: dict[str, str],
    st_days: pl.DataFrame,
) -> pl.DataFrame:
    panel = panel.sort(["symbol", "date"])
    if not fund.is_empty():
        panel = panel.join_asof(
            fund.sort(["symbol", "known_date"]),
            left_on="date", right_on="known_date", by="symbol", strategy="backward",
        )
    if not annual.is_empty():
        panel = panel.sort(["symbol", "date"]).join_asof(
            annual.sort(["symbol", "known_date"]).rename({"known_date": "annual_known_date"}),
            left_on="date", right_on="annual_known_date", by="symbol", strategy="backward",
        )
    if not shares.is_empty():
        panel = panel.sort(["symbol", "date"]).join_asof(
            shares, left_on="date", right_on="period_end", by="symbol", strategy="backward",
        )
    names_df = pl.DataFrame({
        "symbol": list(names.keys()),
        "current_name": list(names.values()),
    })
    if names_df.height:
        panel = panel.join(names_df.unique("symbol"), on="symbol", how="left")
    if not st_days.is_empty():
        panel = panel.join(
            st_days.with_columns(pl.lit(True).alias("_hist_st")),
            on=["symbol", "date"], how="left",
        )
    if "_hist_st" not in panel.columns:
        panel = panel.with_columns(pl.lit(False).alias("_hist_st"))
    if "current_name" not in panel.columns:
        panel = panel.with_columns(pl.lit(None, dtype=pl.String).alias("current_name"))
    name_u = pl.col("current_name").fill_null("").str.to_uppercase()
    panel = panel.with_columns([
        pl.col("_hist_st").fill_null(False),
        (
            name_u.str.starts_with("ST")
            | name_u.str.starts_with("*ST")
            | name_u.str.contains("退")
        ).alias("_name_st"),
    ]).with_columns((pl.col("_hist_st") | pl.col("_name_st")).alias("is_st"))
    return panel


# ── 质量 / 估值特征 ─────────────────────────────────────────────────────


def _add_features(df: pl.DataFrame) -> pl.DataFrame:
    df = df.with_columns([
        pl.when((pl.col("raw_close") > 0) & (pl.col("total_shares") > 0))
        .then(pl.col("raw_close") * pl.col("total_shares")).otherwise(None).alias("mcap"),
        pl.when(pl.col("total_equity") > 0)
        .then(pl.col("ttm_ni") / pl.col("total_equity")).otherwise(None).alias("roe"),
        pl.when((pl.col("ttm_rev") > 0) & pl.col("ttm_opcost").is_not_null())
        .then((pl.col("ttm_rev") - pl.col("ttm_opcost")) / pl.col("ttm_rev")).otherwise(None).alias("gm"),
        pl.when(pl.col("ttm_ni") > 0)
        .then(pl.col("ttm_ocf") / pl.col("ttm_ni")).otherwise(None).alias("ocf_ni"),
        pl.when(pl.col("total_assets") > 0)
        .then(pl.col("total_liabilities") / pl.col("total_assets")).otherwise(None).alias("debt"),
    ]).with_columns([
        pl.when((pl.col("mcap") > 0) & (pl.col("ttm_ni") > 0))
        .then(pl.col("mcap") / pl.col("ttm_ni")).otherwise(None).alias("pe_ttm"),
        pl.when((pl.col("mcap") > 0) & (pl.col("total_equity") > 0))
        .then(pl.col("mcap") / pl.col("total_equity")).otherwise(None).alias("pb"),
        pl.when((pl.col("mcap") > 0) & pl.col("ttm_ocf").is_not_null() & pl.col("ttm_capex").is_not_null())
        .then((pl.col("ttm_ocf") - pl.col("ttm_capex")) / pl.col("mcap")).otherwise(None).alias("fcf_yield"),
        pl.when(pl.col("known_date").is_not_null())
        .then((pl.col("date") - pl.col("known_date")).dt.total_days()).otherwise(None).alias("fund_age_days"),
    ])

    def pct_rank(col: str, valid_expr: pl.Expr | None = None) -> pl.Expr:
        v = pl.col(col)
        mask = v.is_not_null()
        if valid_expr is not None:
            mask = mask & valid_expr
        val = pl.when(mask).then(v)
        ind_n = mask.sum().over(["date", "industry"])
        rank = val.rank("average", descending=False).over(["date", "industry"])
        return pl.when(
            (ind_n >= MIN_INDUSTRY) & mask & rank.is_not_null() & (ind_n > 1)
        ).then((rank - 1) / (ind_n - 1)).otherwise(None)

    df = df.with_columns([
        pct_rank("mcap", pl.col("mcap") > 0).alias("mcap_pct"),
        pct_rank("ttm_rev", pl.col("ttm_rev") > 0).alias("rev_pct"),
        pct_rank("roe").alias("roe_pct"),
        pct_rank("gm").alias("gm_pct"),
        pct_rank("ocf_ni").alias("ocf_ni_pct"),
        pct_rank("rev_yoy").alias("rev_yoy_pct"),
        pct_rank("debt").alias("debt_pct"),
        pct_rank("pe_ttm", pl.col("pe_ttm") > 0).alias("pe_pct"),
        pct_rank("pb", pl.col("pb") > 0).alias("pb_pct"),
        pct_rank("fcf_yield").alias("fcf_pct"),
    ]).with_columns([
        (1.0 - pl.col("debt_pct")).alias("low_debt_pct"),
        (1.0 - pl.col("pe_pct")).alias("cheap_pe"),
        (1.0 - pl.col("pb_pct")).alias("cheap_pb"),
    ])

    q_cols = ["roe_pct", "gm_pct", "ocf_ni_pct", "rev_yoy_pct", "low_debt_pct"]
    q_n = pl.sum_horizontal([pl.when(pl.col(c).is_not_null()).then(1).otherwise(0) for c in q_cols])
    q_mean = pl.mean_horizontal([pl.col(c) for c in q_cols])
    v_cols = ["cheap_pe", "cheap_pb", "fcf_pct"]
    v_n = pl.sum_horizontal([pl.when(pl.col(c).is_not_null()).then(1).otherwise(0) for c in v_cols])
    v_mean = pl.mean_horizontal([pl.col(c) for c in v_cols])
    df = df.with_columns([
        q_n.alias("quality_n"),
        v_n.alias("value_n"),
        pl.when(
            (q_n >= 4) & (pl.col("ttm_ni") > 0) & (pl.col("ttm_ocf") > 0)
            & (pl.col("total_equity") > 0) & (pl.col("fund_age_days") <= MIN_FUND_AGE)
        ).then(q_mean).otherwise(None).alias("quality_score"),
        pl.when(
            (v_n >= 2) & (pl.col("pe_ttm") > 0) & (pl.col("ttm_ni") > 0)
            & (pl.col("fund_age_days") <= MIN_FUND_AGE)
        ).then(v_mean).otherwise(None).alias("value_score"),
    ])
    qcut = (
        df.filter(pl.col("quality_score").is_not_null())
        .group_by("date").agg(pl.col("quality_score").quantile(QUALITY_CUT).alias("_qcut"))
    )
    vcut = (
        df.filter(pl.col("value_score").is_not_null())
        .group_by("date").agg(pl.col("value_score").quantile(VALUE_CUT).alias("_vcut"))
    )
    df = df.join(qcut, on="date", how="left").join(vcut, on="date", how="left")
    df = df.with_columns([
        pl.when(
            (pl.col("quality_score") >= pl.col("_qcut"))
            & (pl.col("ttm_ni") > 0) & (pl.col("ttm_ocf") > 0)
            & (pl.col("total_equity") > 0) & (pl.col("annual_ni") > 0)
            & (pl.col("fund_age_days") <= MIN_FUND_AGE)
        ).then(True).otherwise(False).alias("good_company"),
        pl.when(
            (pl.col("value_score") >= pl.col("_vcut"))
            & (pl.col("pe_ttm") > 0) & (pl.col("ttm_ni") > 0)
            & (pl.col("fund_age_days") <= MIN_FUND_AGE)
        ).then(True).otherwise(False).alias("good_price"),
        pl.when(
            (pl.col("mcap_pct") >= 0.8) & (pl.col("rev_pct") >= 0.6)
            & (pl.col("ttm_ni") > 0) & (pl.col("roe_pct") >= 0.5)
        ).then(True).otherwise(False).alias("core"),
    ]).with_columns(
        (pl.col("good_company") & pl.col("good_price")).alias("qv")
    )
    return df.drop(["_qcut", "_vcut"])


# ── 历史面板与执行收益 ───────────────────────────────────────────────────


def _build_history(data_dir: Path, sample_every: int) -> pl.DataFrame:
    k = _load_prices(data_dir)
    all_dates: list[date] = sorted(k["date"].unique().to_list())
    window_dates = [d for d in all_dates if d >= WINDOW_START]
    sample_dates = window_dates[::sample_every]
    sample_set = set(sample_dates)

    # 状态机：每只股票的完整序列（从 2021-01 预热，样本日要求至少 500 日历史）
    state_rows: list[dict] = []
    for sub in k.partition_by("symbol", as_dict=False):
        if sub.height < MIN_DAYS + 1:
            continue
        sub = sub.sort("date")
        sym = str(sub["symbol"][0])
        dates = sub["date"].to_list()
        closes = sub["adj_close"].to_list()
        if not any(d in sample_set for d in dates):
            continue
        try:
            lc = Lifecycle(
                sym,
                sub.select(["date", pl.col("adj_close").alias("close")]),
                THRESHOLD,
                with_stats=False,
            )
        except (ValueError, IndexError):
            continue
        pts = lc.points
        for i, d in enumerate(dates):
            if d not in sample_set or i < MIN_DAYS:
                continue
            p = pts[i]
            now = float(closes[i])
            if not now or now <= 0:
                continue
            gap = _gap(
                p.state, now, p.low_px, p.high_px,
                lc.band_up, lc.theta_up, lc.band_dn, lc.theta_dn,
            )
            seg = _seg_key(p.state, gap)
            if seg in STAGES:
                state_rows.append({
                    "symbol": sym, "date": d, "stage": seg, "state": p.state,
                    "gap_pp": float(gap),
                })
    if not state_rows:
        raise SystemExit("没有低位状态记录")
    state_df = pl.DataFrame(state_rows).with_columns(pl.col("date").cast(pl.Date))

    panel = (
        k.filter(pl.col("date").is_in(sample_dates))
        .select(["symbol", "date", "adj_open", "adj_close", "amount", "dd250"])
        .join(state_df, on=["symbol", "date"], how="left")
    )

    meta = _load_signal_meta(data_dir, sample_dates)
    names = _name_map(data_dir)
    fund, annual = _load_statements(data_dir)
    shares = _load_shares(data_dir)
    st_days = _load_st_days(data_dir)
    panel = _attach_reference(panel, fund, annual, shares, names, st_days)

    # 行业映射（当前一级；缺失回退由 _load_industry_map 处理）
    ind_map = _load_industry_map(data_dir)
    ind_df = pl.DataFrame({"symbol": list(ind_map.keys()), "industry_map": list(ind_map.values())})
    if ind_df.height:
        panel = panel.join(ind_df.unique("symbol"), on="symbol", how="left")
    else:
        panel = panel.with_columns(pl.lit(None, dtype=pl.String).alias("industry_map"))
    panel = panel.with_columns(pl.col("industry_map").alias("industry")).drop("industry_map")

    # 信号日成交额/涨停/原始收盘来自 enriched；先去掉 kline_daily 的 amount 以免重名
    panel = panel.drop("amount")
    if not meta.is_empty():
        panel = panel.join(meta, on=["symbol", "date"], how="left")
    else:
        panel = panel.with_columns([
            pl.lit(None, dtype=pl.Float64).alias("raw_close"),
            pl.lit(None, dtype=pl.Float64).alias("amount"),
            pl.lit(None, dtype=pl.Int64).alias("boards"),
        ])
    panel = _add_features(panel)

    # 执行收益与基准
    date_idx = {d: i for i, d in enumerate(all_dates)}
    sample_idx = [date_idx[d] for d in sample_dates]
    # 保留所有样本日的 legs（尾部 horizon 自然缺 exit），按每个 h 单独过滤
    legs_all = pl.DataFrame({
        "signal_date": [all_dates[i] for i in sample_idx if i + 1 < len(all_dates)],
        "entry_date": [all_dates[i + 1] for i in sample_idx if i + 1 < len(all_dates)],
    })
    entry = (
        k.select(["symbol", "date", "adj_open"])
        .filter(pl.col("date").is_in(legs_all["entry_date"].to_list()))
        .rename({"date": "entry_date", "adj_open": "entry_open"})
    )
    leg_entry = legs_all.join(entry, on="entry_date", how="inner")
    for h in HORIZONS:
        exits = pl.DataFrame({
            "signal_date": [
                all_dates[i] for i in sample_idx if i + 1 + h < len(all_dates)
            ],
            "exit_date": [
                all_dates[i + 1 + h] for i in sample_idx if i + 1 + h < len(all_dates)
            ],
        })
        exit_df = (
            k.select(["symbol", "date", "adj_open"])
            .filter(pl.col("date").is_in(exits["exit_date"].to_list()))
            .rename({"date": "exit_date", "adj_open": "exit_open"})
        )
        ex = (
            leg_entry.join(exits, on="signal_date", how="inner")
            .join(exit_df, on=["symbol", "exit_date"], how="left")
            .with_columns((pl.col("exit_open") / pl.col("entry_open") - 1.0).alias(f"exec{h}"))
            .select(["symbol", "signal_date", f"exec{h}"])
        )
        panel = panel.join(
            ex, left_on=["symbol", "date"], right_on=["symbol", "signal_date"], how="left"
        )
        mkt = ex.group_by("signal_date").agg(pl.col(f"exec{h}").mean().alias(f"mkt_exec{h}"))
        panel = panel.join(mkt, left_on="date", right_on="signal_date", how="left")
        # 行业×市值档基准
        panel = _size_bucket(panel)
        base = panel.filter(
            pl.col(f"exec{h}").is_not_null() & pl.col("industry").is_not_null()
            & pl.col("size_bucket").is_not_null()
        )
        cell = base.group_by(["date", "industry", "size_bucket"]).agg([
            pl.col(f"exec{h}").mean().alias(f"_bench_cell{h}"),
            pl.len().alias(f"_n_cell{h}"),
        ])
        ind = base.group_by(["date", "industry"]).agg([
            pl.col(f"exec{h}").mean().alias(f"_bench_ind{h}"),
            pl.len().alias(f"_n_ind{h}"),
        ])
        panel = panel.join(cell, on=["date", "industry", "size_bucket"], how="left").join(
            ind, on=["date", "industry"], how="left"
        )
        panel = panel.with_columns(
            pl.when(pl.col(f"_n_cell{h}") >= 5).then(pl.col(f"_bench_cell{h}"))
            .when(pl.col(f"_n_ind{h}") >= 5).then(pl.col(f"_bench_ind{h}"))
            .otherwise(pl.col(f"mkt_exec{h}")).alias(f"bench{h}")
        ).with_columns([
            (pl.col(f"exec{h}") - pl.col(f"bench{h}")).alias(f"excess_is{h}"),
            (pl.col(f"exec{h}") - pl.col(f"mkt_exec{h}")).alias(f"excess_mkt{h}"),
        ]).drop([
            f"_bench_cell{h}", f"_n_cell{h}", f"_bench_ind{h}", f"_n_ind{h}",
        ])
    return panel.with_columns(pl.col("date").dt.year().alias("year")).sort(["date", "symbol"])


def _size_bucket(panel: pl.DataFrame) -> pl.DataFrame:
    if "size_bucket" in panel.columns:
        return panel
    panel = panel.with_columns([
        pl.col("mcap").rank("average").over("date").alias("_mrank"),
        pl.col("mcap").is_not_null().sum().over("date").alias("_mn"),
    ]).with_columns(
        pl.when(pl.col("mcap").is_not_null() & (pl.col("_mn") > 1))
        .then((pl.col("_mrank") - 1) / (pl.col("_mn") - 1)).otherwise(None).alias("mcap_mkt_pct")
    ).with_columns(
        pl.when(pl.col("mcap_mkt_pct") < 1 / 3).then(0)
        .when(pl.col("mcap_mkt_pct") < 2 / 3).then(1)
        .when(pl.col("mcap_mkt_pct").is_not_null()).then(2)
        .otherwise(None).alias("size_bucket")
    ).drop(["_mrank", "_mn"])
    return panel


# ── 统计 ────────────────────────────────────────────────────────────────


def _stats(df: pl.DataFrame, h: int, cost: float = BASE_COST) -> dict | None:
    if df.is_empty():
        return None
    ex = df[f"exec{h}"]
    ne = df[f"excess_is{h}"] - cost
    me = df[f"excess_mkt{h}"] - cost
    fwd_med = ex.median()
    return {
        "n": int(df.height),
        "n_dates": int(df["date"].n_unique()),
        "gross_median": round(float(fwd_med), 4) if fwd_med is not None else None,
        "gross_mean": round(float(ex.mean()), 4),
        "gross_win": round(float((ex > 0).mean()), 4),
        "net_median": round(float((ex - cost).median()), 4),
        "net_mean": round(float((ex - cost).mean()), 4),
        "net_win": round(float(((ex - cost) > 0).mean()), 4),
        "excess_is_median": round(float(df[f"excess_is{h}"].median()), 4),
        "excess_is_mean": round(float(df[f"excess_is{h}"].mean()), 4),
        "net_excess_is_median": round(float(ne.median()), 4),
        "net_excess_is_mean": round(float(ne.mean()), 4),
        "net_excess_is_win": round(float((ne > 0).mean()), 4),
        "excess_mkt_median": round(float(df[f"excess_mkt{h}"].median()), 4),
        "excess_mkt_mean": round(float(df[f"excess_mkt{h}"].mean()), 4),
        "net_excess_mkt_median": round(float(me.median()), 4),
        "net_excess_mkt_mean": round(float(me.mean()), 4),
        "net_excess_mkt_win": round(float((me > 0).mean()), 4),
    }


def _by_year(df: pl.DataFrame, h: int) -> dict:
    out = {}
    for label, filt in (
        ("all", pl.lit(True)),
        ("2023", pl.col("year") == 2023),
        ("2024", pl.col("year") == 2024),
        ("2025", pl.col("year") == 2025),
        ("2026", pl.col("year") == 2026),
    ):
        sub = df.filter(filt)
        s = _stats(sub, h)
        if s is not None:
            s["costs"] = {
                f"{c:.3f}": _stats(sub, h, c) for c in COSTS
            }
            out[label] = s
    return out


def _block_bootstrap(
    df: pl.DataFrame, h: int = PRIMARY_H, block: int = BOOT_BLOCK, reps: int = BOOT_REPS
) -> dict | None:
    """按信号日的环形块自助；统计日等权净超额均值（对行业×市值档）。"""
    if df.is_empty():
        return None
    d = (
        df.select(["date", pl.col(f"excess_is{h}").alias("_e")])
        .with_columns((pl.col("_e") - BASE_COST).alias("_ne"))
        .group_by("date").agg(pl.col("_ne").mean().alias("_ne"))
        .sort("date")
    )
    vals = d["_ne"].drop_nulls().to_numpy()
    n = vals.size
    if n == 0:
        return None
    rng = np.random.default_rng(BOOT_SEED)
    nblocks = math.ceil(n / block)
    means = np.empty(reps, dtype=float)
    for r in range(reps):
        starts = rng.integers(0, n, nblocks)
        chunks = [vals[(np.arange(s, s + block) % n)] for s in starts]
        sample = np.concatenate(chunks)[:n]
        means[r] = sample.mean()
    return {
        "n_dates": int(n),
        "mean": round(float(vals.mean()), 4),
        "ci95_low": round(float(np.quantile(means, 0.025)), 4),
        "ci95_high": round(float(np.quantile(means, 0.975)), 4),
        "block": block,
        "reps": reps,
    }


# ── 当前截面 ────────────────────────────────────────────────────────────


def _latest_dd250(data_dir: Path, as_of: date) -> pl.DataFrame:
    root = data_dir / "kline_daily_enriched"
    dirs = sorted(
        d for d in root.glob("date=*")
        if d.name.split("=", 1)[1] <= as_of.isoformat()
        and (d / "part.parquet").is_file()
    )[-250:]
    if not dirs:
        return pl.DataFrame(schema={"symbol": pl.String, "dd250": pl.Float64})
    files = [str(d / "part.parquet") for d in dirs]
    k = (
        pl.scan_parquet(files).select(["symbol", "date", "raw_close"]).collect()
        .with_columns([
            pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            pl.col("date").cast(pl.Date),
        ])
        .unique(subset=["symbol", "date"], keep="first")
        .sort(["symbol", "date"])
    )
    return (
        k.with_columns(
            pl.col("raw_close").rolling_max(250, min_samples=60).over("symbol").alias("_hi")
        )
        .with_columns((pl.col("raw_close") / pl.col("_hi") - 1.0).alias("dd250"))
        .group_by("symbol").last()
        .select(["symbol", "dd250"])
    )


def _build_snapshot(data_dir: Path) -> dict:
    prog = pl.read_parquet(data_dir / "stock_state_progress.parquet")
    as_of = date.fromisoformat(str(prog["as_of"][0]))
    names = _name_map(data_dir)
    ind_map = _load_industry_map(data_dir)
    meta = _load_signal_meta(data_dir, [as_of])
    fund, annual = _load_statements(data_dir)
    shares = _load_shares(data_dir)
    st_days = _load_st_days(data_dir)

    panel = prog.select(["symbol", "name", "state", "gap_pp", "ind"]).with_columns([
        pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
        pl.lit(as_of).cast(pl.Date).alias("date"),
    ])
    panel = _attach_reference(panel, fund, annual, shares, names, st_days)
    if "name" in panel.columns and "current_name" in panel.columns:
        panel = panel.with_columns(
            pl.coalesce([pl.col("current_name"), pl.col("name")]).alias("current_name")
        )
    if not meta.is_empty():
        panel = panel.join(meta.select(["symbol", "date", "raw_close", "amount", "boards"]), on=["symbol", "date"], how="left")
    else:
        panel = panel.with_columns([
            pl.lit(None, dtype=pl.Float64).alias("raw_close"),
            pl.lit(None, dtype=pl.Float64).alias("amount"),
            pl.lit(None, dtype=pl.Int64).alias("boards"),
        ])
    ind_df = pl.DataFrame({"symbol": list(ind_map.keys()), "industry_map": list(ind_map.values())})
    panel = panel.join(ind_df.unique("symbol"), on="symbol", how="left") if ind_df.height else panel.with_columns(pl.lit(None, dtype=pl.String).alias("industry_map"))
    panel = panel.with_columns(
        pl.coalesce([pl.col("industry_map"), pl.col("ind")]).alias("industry")
    )
    panel = _add_features(panel)
    dd = _latest_dd250(data_dir, as_of)
    panel = panel.join(dd, on="symbol", how="left")
    # stage 需要 state + gap；逐行算（5300 行，开销很小）
    stages = []
    for st, gap in panel.select(["state", "gap_pp"]).iter_rows():
        if st in ("downtrend", "bottom_forming") and gap is not None:
            seg = _seg_key(st, float(gap))
            stages.append(seg if seg in STAGES else None)
        else:
            stages.append(None)
    panel = panel.with_columns(pl.Series("stage", stages, dtype=pl.String))

    pool = panel.filter(pl.col("stage").is_in(list(STAGES))).filter(~pl.col("is_st"))
    allm = panel.filter(~pl.col("is_st"))

    def desc(d: pl.DataFrame) -> dict:
        n = d.height
        def share(col: str) -> float | None:
            if n == 0:
                return None
            return round(float(d[col].fill_null(False).mean()), 4)
        return {
            "n": n,
            "core_pct": share("core"),
            "good_company_pct": share("good_company"),
            "good_price_pct": share("good_price"),
            "qv_pct": share("qv"),
            "core_value_pct": round(float((d["core"].fill_null(False) & d["good_price"].fill_null(False)).mean()), 4) if n else None,
            "median_mcap": _num(d["mcap"].median()),
            "median_roe": _num(d["roe"].median()),
            "median_pe": _num(d["pe_ttm"].median()),
            "median_pb": _num(d["pb"].median()),
            "median_quality": _num(d["quality_score"].median()),
            "median_value": _num(d["value_score"].median()),
            "loss_share": round(float((d["ttm_ni"] <= 0).fill_null(False).mean()), 4) if n else None,
            "pe_missing_share": round(float(d["pe_ttm"].is_null().mean()), 4) if n else None,
        }

    def corr(d: pl.DataFrame, a: str, b: str) -> float | None:
        sub = d.select([a, b]).drop_nulls()
        if sub.height < 10:
            return None
        return _num(sub.select(pl.corr(a, b, method="pearson")).item())

    def examples(d: pl.DataFrame, expr: pl.Expr | None, sort_col: str, limit: int) -> list[dict]:
        x = d.filter(expr) if expr is not None else d
        x = x.sort(sort_col, descending=True).head(limit)
        cols = [
            "symbol", "current_name", "industry", "stage", "mcap", "roe", "pe_ttm",
            "pb", "fcf_yield", "quality_score", "value_score", "good_company",
            "good_price", "core", "qv",
        ]
        out = []
        for r in x.select([c for c in cols if c in x.columns]).iter_rows(named=True):
            out.append({k: _round(v) for k, v in r.items()})
        return out

    out = {
        "as_of": as_of.isoformat(),
        "n_all": int(allm.height),
        "n_low": int(pool.height),
        "low": desc(pool),
        "all": desc(allm),
        "low_vs_all": {},
        "stages": {s: desc(pool.filter(pl.col("stage") == s)) for s in STAGES},
        "correlations": {
            "low_dd250_value": corr(pool, "dd250", "value_score"),
            "low_dd250_pe_pct": corr(pool, "dd250", "pe_pct"),
            "all_dd250_value": corr(allm, "dd250", "value_score"),
            "low_quality_value": corr(pool, "quality_score", "value_score"),
        },
        "examples": {
            "largest_low": examples(pool, None, "mcap", 10),
            "good_company_not_price": examples(
                pool, pl.col("good_company") & ~pl.col("good_price"), "mcap", 10
            ),
            "qv_low": examples(pool, pl.col("qv"), "mcap", 15),
            "core_low": examples(pool, pl.col("core"), "mcap", 10),
        },
        "counts": {
            "core_low": int(pool.filter(pl.col("core")).height),
            "good_company_low": int(pool.filter(pl.col("good_company")).height),
            "good_price_low": int(pool.filter(pl.col("good_price")).height),
            "qv_low": int(pool.filter(pl.col("qv")).height),
            "good_company_not_price_low": int(
                pool.filter(pl.col("good_company") & ~pl.col("good_price")).height
            ),
        },
    }
    for k in ("core_pct", "good_company_pct", "good_price_pct", "qv_pct", "median_pe", "median_pb"):
        a, b = out["low"].get(k), out["all"].get(k)
        out["low_vs_all"][k] = {
            "low": a,
            "all": b,
            "delta": round(a - b, 4) if (a is not None and b is not None) else None,
        }
    return out


def _num(v) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, 6) if math.isfinite(f) else None


def _round(v):
    if isinstance(v, np.generic):
        v = v.item()
    if isinstance(v, float):
        return round(v, 6)
    return v


# ── 主流程 ──────────────────────────────────────────────────────────────


def _arm_frames(df: pl.DataFrame, h: int) -> dict[str, pl.DataFrame]:
    common = (
        pl.col(f"exec{h}").is_not_null()
        & pl.col(f"bench{h}").is_not_null()
        & (pl.col("amount") >= 1.0e8)
        & (pl.col("boards").fill_null(0) == 0)
        & (~pl.col("is_st"))
    )
    low = df.filter(common & pl.col("stage").is_in(list(STAGES)) & (pl.col("dd250") <= -0.10))
    allm = df.filter(common)
    frames: dict[str, pl.DataFrame] = {}
    for name, sub in (("pooled_low", low), ("all_market", allm), *[(s, low.filter(pl.col("stage") == s)) for s in STAGES]):
        frames[name] = {
            "base": sub,
            "Q": sub.filter(pl.col("good_company")),
            "V": sub.filter(pl.col("good_price")),
            "QV": sub.filter(pl.col("qv")),
            "core_V": sub.filter(pl.col("core") & pl.col("good_price")),
        }
    return frames


def run(data_dir: Path, sample_every: int = SAMPLE_EVERY) -> dict:
    t0 = time.time()
    out: dict = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "window": {
            "start": WINDOW_START.isoformat(),
            "end": "2026-12-17",
            "history_from": HISTORY_START,
            "sample_every": sample_every,
            "primary_horizon": PRIMARY_H,
            "horizons": list(HORIZONS),
            "base_cost": BASE_COST,
            "costs": list(COSTS),
            "industry_min_n": MIN_INDUSTRY,
            "quality_cut": QUALITY_CUT,
            "value_cut": VALUE_CUT,
        },
        "definitions": {
            "quality": "TTM ROE/毛利率/经营现金流÷净利润/营收同比/低杠杆 的行业内分位等权均值（≥4 项）；门槛 TTM 净利>0、TTM 经营现金流>0、权益>0、最新年报净利>0、财务≤540天",
            "good_company": "quality_score ≥ 当日全市场有效值 70% 分位 且通过质量门槛",
            "core": "行业内市值分位≥0.8 且营收分位≥0.6 且 TTM 净利>0 且 ROE 行业分位≥0.5",
            "value": "PE_TTM/PB/FCF收益率 行业分位等权（≥2项，PE>0）+ 盈利门槛；good_price=value_score≥当日全市场 70% 分位",
            "fundamentals": "季报累计值合成 TTM；known_date=法定披露截止日（Q1 4-30/H1 8-31/Q3 10-31/年报次年4-30）；不用错位的 announce_date",
            "execution": "t+1 复权开盘买 → t+1+h 复权开盘卖；h=20/60/120，主口径60；主基准=同日同行业×全市场市值三分位等权；成本0.20%（敏感0.10/0.30）",
            "prereg": "docs/low-position-quality-value-prereg-20261217.md",
        },
        "snapshot": None,
        "arms": {},
        "bootstrap": {},
        "decisions": {},
        "caveat": (
            "每5交易日抽样且60日持有高度重叠（块自助部分修正）；行业为当前分类、历史ST表覆盖不全；"
            "财务公告日用法定期限、可能存在实际公告更早但保守延迟；质量/估值均为行业相对分位，非内在价值；"
            "2023年仅10-12月。方向性证据，不是显著性结论。"
        ),
    }

    panel = _build_history(data_dir, sample_every)
    out["window"]["n_rows"] = int(panel.height)
    out["window"]["n_dates"] = int(panel["date"].n_unique())
    out["snapshot"] = _build_snapshot(data_dir)

    for h in HORIZONS:
        frames = _arm_frames(panel, h)
        for group, arms in frames.items():
            out["arms"].setdefault(group, {})
            for arm, sub in arms.items():
                out["arms"][group].setdefault(arm, {})[str(h)] = _by_year(sub, h)

    # 主候选的块自助 + 判据
    frames60 = _arm_frames(panel, PRIMARY_H)
    for group, arm in BOOTSTRAP_ARMS:
        sub = frames60[group][arm]
        out["bootstrap"][f"{group}:{arm}"] = _block_bootstrap(sub, PRIMARY_H)
        out["decisions"][f"{group}:{arm}"] = _decide(out, group, arm, sub)
    out["window"]["elapsed_s"] = round(time.time() - t0, 1)
    return out


def _decide(out: dict, group: str, arm: str, sub: pl.DataFrame) -> dict:
    reasons: list[str] = []
    h = PRIMARY_H
    base = out["arms"][group]["base"][str(h)]
    cand = out["arms"][group][arm][str(h)]
    for y in ("2025", "2026"):
        x = cand.get(y)
        if x is None:
            reasons.append(f"{y} 无样本")
            continue
        if x["n"] < 100:
            reasons.append(f"{y} n={x['n']}<100")
        if x["n_dates"] < 10:
            reasons.append(f"{y} dates={x['n_dates']}<10")
        if not (x["net_excess_is_median"] > 0):
            reasons.append(f"{y} 净超额中位 {x['net_excess_is_median']:+.2%}≤0")
        if not (x["net_excess_is_win"] > 0.5):
            reasons.append(f"{y} 净超额胜率 {x['net_excess_is_win']:.1%}≤50%")
        c03 = (x.get("costs") or {}).get("0.003")
        if c03 is None or not (c03["net_excess_is_median"] > 0):
            reasons.append(f"{y} cost0.30% 净超额中位≤0")
    better = 0
    for y in ("2024", "2025", "2026"):
        b = base.get(y)
        x = cand.get(y)
        if b and x and x["net_excess_is_median"] > b["net_excess_is_median"]:
            better += 1
    if better < 2:
        reasons.append(f"优于同组 base 的年度数={better}<2")
    boot = out["bootstrap"].get(f"{group}:{arm}")
    if boot is None or boot["ci95_low"] <= 0:
        reasons.append(f"块自助 95% CI 下界 {boot['ci95_low'] if boot else 'NA'}≤0")
    return {"passed": not reasons, "reasons": reasons, "better_years": better}


def _write(data_dir: Path, payload: dict) -> Path:
    folder = data_dir / "low_position"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "quality_value.json"
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    tmp.replace(target)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="低位潜伏 · 好公司×好价格预注册检验")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--sample-every", type=int, default=SAMPLE_EVERY)
    args = parser.parse_args()
    payload = run(args.data_dir, sample_every=max(1, args.sample_every))
    target = _write(args.data_dir, payload)
    print(f"写入 {target} elapsed={payload['window']['elapsed_s']}s")
    snap = payload["snapshot"]
    print(f"\n== snapshot {snap['as_of']} low={snap['n_low']} all={snap['n_all']}")
    for k in ("core_pct", "good_company_pct", "good_price_pct", "qv_pct", "median_pe", "median_pb"):
        print(f"  {k}: low={snap['low'][k]} all={snap['all'][k]}")
    print(f"  counts: {snap['counts']}")
    for group in ("pooled_low", "bf_early", "all_market"):
        print(f"\n== {group} (60d net excess vs industry-size median)")
        for arm in ("base", "Q", "V", "QV", "core_V"):
            x = payload["arms"].get(group, {}).get(arm, {}).get("60", {})
            line = []
            for y in ("2024", "2025", "2026"):
                v = x.get(y)
                if v:
                    line.append(f"{y} n={v['n']} ex={v['net_excess_is_median']:+.2%} win={v['net_excess_is_win']:.1%}")
            print(f"  {arm}: " + " | ".join(line))
    for k, v in payload["decisions"].items():
        print(f"decision {k}: passed={v['passed']} reasons={v['reasons']}")


if __name__ == "__main__":
    main()
