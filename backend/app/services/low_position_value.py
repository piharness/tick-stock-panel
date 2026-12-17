"""低位潜伏 · 好公司 / 好价格体检口径（页面与预注册脚本共用）。

只做当前截面的描述性体检，不改候选池、不输出买卖判定：
- 质量分：行业内的 TTM ROE / 毛利率 / 经营现金流÷净利润 / 营收同比 / 低杠杆分位等权；
- 行业核心：行业内市值前 20% + 营收前 40% + TTM 盈利 + ROE 不低于行业中位；
- 好价格：PE_TTM / PB / FCF 收益率的行业便宜度分位，前 30%（PE>0、盈利）。

财务公告日使用法定披露截止日（Q1 4-30、H1 8-31、Q3 10-31、年报次年 4-30），
不使用历史数据里错位的 `announce_date`。所有阈值与定义见
`docs/low-position-quality-value-prereg-20261217.md`。
"""
from __future__ import annotations

import math
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

from app.services.stock_state import _seg_key

STAGES: tuple[str, ...] = ("dt_ready", "bf_early", "bf_ready")
QUALITY_CUT = 0.70
VALUE_CUT = 0.70
MIN_INDUSTRY = 10
MIN_FUND_AGE = 540

FUND_COLS = (
    "known_date", "ttm_rev", "ttm_opcost", "ttm_ni", "ttm_ocf", "ttm_capex",
    "total_assets", "total_liabilities", "total_equity", "roe", "gm", "ocf_ni",
    "debt", "rev_yoy",
)

DEFINITIONS = {
    "quality": "TTM ROE/毛利率/经营现金流÷净利润/营收同比/低杠杆 行业内分位等权（≥4项）；门槛 TTM 净利>0、TTM 经营现金流>0、权益>0、最新年报净利>0、财务≤540天",
    "good_company": "质量分 ≥ 当日全市场有效值 70% 分位（质量前 30%）且通过质量门槛",
    "core": "行业内市值分位≥0.8、营收分位≥0.6、TTM 净利>0、ROE 行业分位≥0.5",
    "value": "PE_TTM/PB/FCF收益率 行业内便宜度分位等权（≥2项、PE>0）+ 盈利门槛",
    "good_price": "估值分 ≥ 当日全市场有效值 70% 分位（便宜前 30%）",
    "fundamentals": "季报累计值合成 TTM；known_date=法定披露截止日，不用错位的 announce_date",
    "caveat": "体检列是当前截面的描述性标签，不参与默认筛选/排序；2023-10→2026-12 与 2015-2023.09 两轮预注册检验均未通过，不构成买卖建议。",
}


def _num(v: Any) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, 6) if math.isfinite(f) else None


def _round(v: Any) -> Any:
    if isinstance(v, bool) or v is None:
        return v
    if hasattr(v, "item"):
        v = v.item()
    if isinstance(v, float):
        return round(v, 6)
    return v


def load_names(data_dir: Path) -> dict[str, str]:
    names: dict[str, str] = {}
    sources = [
        (data_dir / "instruments" / "instruments.parquet", "symbol", "name"),
        (data_dir / "ext_data" / "ext_hy_ths" / "part.parquet", "symbol", "股票简称"),
        (data_dir / "ext_data" / "ext_gn_ths" / "part.parquet", "symbol", "股票简称"),
        (data_dir / "stock_state_progress.parquet", "symbol", "name"),
    ]
    for path, sym_col, name_col in sources:
        if not path.is_file():
            continue
        try:
            df = pl.read_parquet(path)
        except (OSError, pl.exceptions.PolarsError):
            continue
        if sym_col not in df.columns or name_col not in df.columns:
            continue
        for sym, name in zip(df[sym_col].to_list(), df[name_col].to_list(), strict=False):
            if sym and name:
                names.setdefault(str(sym).upper(), str(name))
    return names


def load_statements(data_dir: Path, min_year: int = 2021) -> tuple[pl.DataFrame, pl.DataFrame]:
    """季报累计值 → TTM；返回 (fund, annual)。缺失时返回空表，由上层补 null。

    `min_year` 是加载的最早报告年度：当前截面只需 2021+，长历史检验需要更早的
    上年同期 TTM（例如 2015 年样本至少要 2011 年报告）。
    """
    try:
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
    except (OSError, pl.exceptions.PolarsError):
        return pl.DataFrame(), pl.DataFrame()

    def norm(df: pl.DataFrame) -> pl.DataFrame:
        return (
            df.with_columns([
                pl.col("period_end").str.to_date(),
                pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            ])
            .filter(pl.col("period_end") >= pl.date(min_year, 1, 1))
            .with_columns([
                pl.col("period_end").dt.year().alias("year"),
                pl.col("period_end").dt.month().alias("month"),
            ])
            .filter(pl.col("month").is_in([3, 6, 9, 12]))
            .sort(["symbol", "period_end"])
            .unique(subset=["symbol", "period_end"], keep="last")
        )

    inc, bal, cf = norm(inc), norm(bal), norm(cf)
    if inc.is_empty() and cf.is_empty():
        return pl.DataFrame(), pl.DataFrame()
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
        "symbol", "year", "month", pl.col("ttm_rev").alias("prev_ttm_rev"),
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
        .select(["symbol", "known_date", pl.col("ttm_ni").alias("annual_ni")])
        .unique(subset=["symbol", "known_date"], keep="last")
        .sort(["symbol", "known_date"])
    )
    return fund, annual


def load_shares(data_dir: Path) -> pl.DataFrame:
    try:
        s = pl.read_parquet(
            data_dir / "financials" / "shares" / "part.parquet",
            columns=["symbol", "period_end", "total_shares"],
        )
    except (OSError, pl.exceptions.PolarsError):
        return pl.DataFrame()
    return (
        s.with_columns([
            pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            pl.col("period_end").cast(pl.Date),
        ])
        .filter((pl.col("total_shares") > 0) & pl.col("period_end").is_not_null())
        .sort(["symbol", "period_end"])
        .unique(subset=["symbol", "period_end"], keep="last")
        .sort(["symbol", "period_end"])
    )


def load_industry_map(data_dir: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        hy = pl.read_parquet(data_dir / "ext_data" / "ext_hy_ths" / "part.parquet")
        for sym, ind in zip(hy["symbol"].to_list(), hy["所属同花顺行业"].to_list(), strict=False):
            if sym and ind:
                out[str(sym).upper()] = str(ind).split("-", 1)[0]
    except (OSError, pl.exceptions.PolarsError, KeyError):
        pass
    try:
        prog = pl.read_parquet(data_dir / "stock_state_progress.parquet", columns=["symbol", "ind"])
        for sym, ind in zip(prog["symbol"].to_list(), prog["ind"].to_list(), strict=False):
            if sym and ind:
                out.setdefault(str(sym).upper(), str(ind))
    except (OSError, pl.exceptions.PolarsError, KeyError):
        pass
    return out


def load_signal_meta(data_dir: Path, dates: list[date]) -> pl.DataFrame:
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


def load_st_days(data_dir: Path) -> pl.DataFrame:
    try:
        st = pl.read_parquet(data_dir / "_st_hist" / "st_days.parquet")
    except (OSError, pl.exceptions.PolarsError):
        return pl.DataFrame(schema={"symbol": pl.String, "date": pl.Date})
    if st.is_empty() or not {"symbol", "date"}.issubset(st.columns):
        return pl.DataFrame(schema={"symbol": pl.String, "date": pl.Date})
    return st.select([
        pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
        pl.col("date").cast(pl.Date),
    ]).unique()


def _ensure(df: pl.DataFrame, cols: dict[str, pl.DataType]) -> pl.DataFrame:
    for name, dtype in cols.items():
        if name not in df.columns:
            df = df.with_columns(pl.lit(None, dtype=dtype).alias(name))
    return df


def attach_reference(
    panel: pl.DataFrame,
    fund: pl.DataFrame,
    annual: pl.DataFrame,
    shares: pl.DataFrame,
    names: dict[str, str],
    st_days: pl.DataFrame,
) -> pl.DataFrame:
    panel = panel.sort(["symbol", "date"])
    if fund.is_empty():
        panel = _ensure(panel, {
            "known_date": pl.Date, "ttm_rev": pl.Float64, "ttm_opcost": pl.Float64,
            "ttm_ni": pl.Float64, "ttm_ocf": pl.Float64, "ttm_capex": pl.Float64,
            "total_assets": pl.Float64, "total_liabilities": pl.Float64,
            "total_equity": pl.Float64, "roe": pl.Float64, "gm": pl.Float64,
            "ocf_ni": pl.Float64, "debt": pl.Float64, "rev_yoy": pl.Float64,
        })
    else:
        panel = panel.join_asof(
            fund.sort(["symbol", "known_date"]),
            left_on="date", right_on="known_date", by="symbol", strategy="backward",
        )
    if annual.is_empty():
        panel = _ensure(panel, {"annual_known_date": pl.Date, "annual_ni": pl.Float64})
    else:
        panel = panel.sort(["symbol", "date"]).join_asof(
            annual.sort(["symbol", "known_date"]).rename({"known_date": "annual_known_date"}),
            left_on="date", right_on="annual_known_date", by="symbol", strategy="backward",
        )
    if shares.is_empty():
        panel = _ensure(panel, {"total_shares": pl.Float64})
    else:
        panel = panel.sort(["symbol", "date"]).join_asof(
            shares, left_on="date", right_on="period_end", by="symbol", strategy="backward",
        )
    names_df = pl.DataFrame({
        "symbol": list(names.keys()), "current_name": list(names.values()),
    })
    if names_df.height:
        panel = panel.join(names_df.unique("symbol"), on="symbol", how="left")
    else:
        panel = _ensure(panel, {"current_name": pl.String})
    if not st_days.is_empty():
        panel = panel.join(
            st_days.with_columns(pl.lit(True).alias("_hist_st")),
            on=["symbol", "date"], how="left",
        )
    else:
        panel = panel.with_columns(pl.lit(None, dtype=pl.Boolean).alias("_hist_st"))
    panel = _ensure(panel, {"_hist_st": pl.Boolean})
    name_u = pl.col("current_name").fill_null("").str.to_uppercase()
    panel = panel.with_columns(
        (pl.col("_hist_st").fill_null(False) | name_u.str.starts_with("ST") | name_u.str.starts_with("*ST") | name_u.str.contains("退")).alias("is_st")
    )
    return panel


def _pct_rank(col: str, valid_expr: pl.Expr | None = None) -> pl.Expr:
    v = pl.col(col)
    mask = v.is_not_null() & pl.col("industry").is_not_null()
    if valid_expr is not None:
        mask = mask & valid_expr
    val = pl.when(mask).then(v)
    ind_n = mask.sum().over(["date", "industry"])
    rank = val.rank("average", descending=False).over(["date", "industry"])
    return pl.when((ind_n >= MIN_INDUSTRY) & mask & rank.is_not_null() & (ind_n > 1)).then(
        (rank - 1) / (ind_n - 1)
    ).otherwise(None)


def add_features(df: pl.DataFrame) -> pl.DataFrame:
    df = _ensure(df, {
        "raw_close": pl.Float64, "total_shares": pl.Float64,
        "ttm_rev": pl.Float64, "ttm_opcost": pl.Float64, "ttm_ni": pl.Float64,
        "ttm_ocf": pl.Float64, "ttm_capex": pl.Float64, "total_assets": pl.Float64,
        "total_liabilities": pl.Float64, "total_equity": pl.Float64,
        "annual_ni": pl.Float64, "known_date": pl.Date, "industry": pl.String,
    })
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
    df = df.with_columns([
        _pct_rank("mcap", pl.col("mcap") > 0).alias("mcap_pct"),
        _pct_rank("ttm_rev", pl.col("ttm_rev") > 0).alias("rev_pct"),
        _pct_rank("roe").alias("roe_pct"),
        _pct_rank("gm").alias("gm_pct"),
        _pct_rank("ocf_ni").alias("ocf_ni_pct"),
        _pct_rank("rev_yoy").alias("rev_yoy_pct"),
        _pct_rank("debt").alias("debt_pct"),
        _pct_rank("pe_ttm", pl.col("pe_ttm") > 0).alias("pe_pct"),
        _pct_rank("pb", pl.col("pb") > 0).alias("pb_pct"),
        _pct_rank("fcf_yield").alias("fcf_pct"),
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
    ]).with_columns((pl.col("good_company") & pl.col("good_price")).alias("qv"))
    return df.drop(["_qcut", "_vcut"])


def latest_dd250(data_dir: Path, as_of: date) -> pl.DataFrame:
    root = data_dir / "kline_daily_enriched"
    dirs = sorted(
        d for d in root.glob("date=*")
        if d.name.split("=", 1)[1] <= as_of.isoformat() and (d / "part.parquet").is_file()
    )[-250:]
    if not dirs:
        return pl.DataFrame(schema={"symbol": pl.String, "dd250": pl.Float64})
    k = (
        pl.scan_parquet([str(d / "part.parquet") for d in dirs])
        .select(["symbol", "date", "raw_close"]).collect()
        .with_columns([
            pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            pl.col("date").cast(pl.Date),
        ])
        .unique(subset=["symbol", "date"], keep="first")
        .sort(["symbol", "date"])
    )
    return (
        k.with_columns(pl.col("raw_close").rolling_max(250, min_samples=60).over("symbol").alias("_hi"))
        .with_columns((pl.col("raw_close") / pl.col("_hi") - 1.0).alias("dd250"))
        .group_by("symbol").last()
        .select(["symbol", "dd250"])
    )


def snapshot_panel(
    data_dir: Path,
    progress: pl.DataFrame | None = None,
    with_dd250: bool = False,
) -> tuple[pl.DataFrame, date]:
    prog = progress if progress is not None else pl.read_parquet(data_dir / "stock_state_progress.parquet")
    if prog.is_empty() or "as_of" not in prog.columns:
        raise ValueError("stock_state_progress 缺少 as_of")
    as_of = date.fromisoformat(str(prog["as_of"][0]))
    for c in ("state", "gap_pp", "name", "ind"):
        if c not in prog.columns:
            prog = prog.with_columns(pl.lit(None).alias(c))
    panel = prog.select(["symbol", "name", "state", "gap_pp", "ind"]).with_columns([
        pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
        pl.lit(as_of).cast(pl.Date).alias("date"),
    ])
    names = load_names(data_dir)
    fund, annual = load_statements(data_dir)
    shares = load_shares(data_dir)
    st_days = load_st_days(data_dir)
    panel = attach_reference(panel, fund, annual, shares, names, st_days)
    panel = panel.with_columns(pl.coalesce([pl.col("current_name"), pl.col("name")]).alias("current_name"))
    meta = load_signal_meta(data_dir, [as_of])
    if not meta.is_empty():
        panel = panel.join(meta.select(["symbol", "date", "raw_close", "amount", "boards"]), on=["symbol", "date"], how="left")
    else:
        panel = _ensure(panel, {"raw_close": pl.Float64, "amount": pl.Float64, "boards": pl.Int64})
    ind_map = load_industry_map(data_dir)
    ind_df = pl.DataFrame({"symbol": list(ind_map.keys()), "industry_map": list(ind_map.values())})
    if ind_df.height:
        panel = panel.join(ind_df.unique("symbol"), on="symbol", how="left")
    else:
        panel = panel.with_columns(pl.lit(None, dtype=pl.String).alias("industry_map"))
    panel = panel.with_columns(pl.coalesce([pl.col("industry_map"), pl.col("ind")]).alias("industry")).drop("industry_map")
    panel = add_features(panel)
    stages = []
    for st, gap in panel.select(["state", "gap_pp"]).iter_rows():
        if st in ("downtrend", "bottom_forming"):
            # 与 low_position._stage_of 一致：gap 缺失时 _seg_key 仍给出默认段
            seg = _seg_key(st, float(gap) if gap is not None else None)
            stages.append(seg if seg in STAGES else None)
        else:
            stages.append(None)
    panel = panel.with_columns(pl.Series("stage", stages, dtype=pl.String))
    if with_dd250:
        panel = panel.join(latest_dd250(data_dir, as_of), on="symbol", how="left")
    return panel, as_of


def _desc(d: pl.DataFrame) -> dict:
    n = d.height
    def share(col: str) -> float | None:
        return round(float(d[col].fill_null(False).mean()), 4) if n else None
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


def _corr(d: pl.DataFrame, a: str, b: str) -> float | None:
    if a not in d.columns or b not in d.columns:
        return None
    sub = d.select([a, b]).drop_nulls()
    if sub.height < 10:
        return None
    return _num(sub.select(pl.corr(a, b)).item())


def build_snapshot(data_dir: Path) -> dict:
    panel, as_of = snapshot_panel(data_dir, with_dd250=True)
    pool = panel.filter(pl.col("stage").is_in(list(STAGES)) & (~pl.col("is_st")))
    allm = panel.filter(~pl.col("is_st"))

    def examples(d: pl.DataFrame, expr: pl.Expr | None, sort_col: str, limit: int) -> list[dict]:
        x = d.filter(expr) if expr is not None else d
        x = x.sort(sort_col, descending=True).head(limit)
        cols = [
            "symbol", "current_name", "industry", "stage", "mcap", "roe", "pe_ttm",
            "pb", "fcf_yield", "quality_score", "value_score", "good_company",
            "good_price", "core", "qv",
        ]
        return [
            {k: _round(v) for k, v in r.items()}
            for r in x.select([c for c in cols if c in x.columns]).iter_rows(named=True)
        ]

    quality_cut = panel["quality_score"].drop_nulls().quantile(QUALITY_CUT) if panel["quality_score"].drop_nulls().len() else None
    value_cut = panel["value_score"].drop_nulls().quantile(VALUE_CUT) if panel["value_score"].drop_nulls().len() else None
    out = {
        "as_of": as_of.isoformat(),
        "n_all": int(allm.height),
        "n_low": int(pool.height),
        "low": _desc(pool),
        "all": _desc(allm),
        "low_vs_all": {},
        "stages": {s: _desc(pool.filter(pl.col("stage") == s)) for s in STAGES},
        "correlations": {
            "low_dd250_value": _corr(pool, "dd250", "value_score"),
            "low_dd250_pe_pct": _corr(pool, "dd250", "pe_pct"),
            "all_dd250_value": _corr(allm, "dd250", "value_score"),
            "low_quality_value": _corr(pool, "quality_score", "value_score"),
        },
        "examples": {
            "largest_low": examples(pool, None, "mcap", 10),
            "good_company_not_price": examples(pool, pl.col("good_company") & ~pl.col("good_price"), "mcap", 10),
            "qv_low": examples(pool, pl.col("qv"), "mcap", 15),
            "core_low": examples(pool, pl.col("core"), "mcap", 10),
        },
        "counts": {
            "core_low": int(pool.filter(pl.col("core")).height),
            "good_company_low": int(pool.filter(pl.col("good_company")).height),
            "good_price_low": int(pool.filter(pl.col("good_price")).height),
            "qv_low": int(pool.filter(pl.col("qv")).height),
            "good_company_not_price_low": int(pool.filter(pl.col("good_company") & ~pl.col("good_price")).height),
        },
        "cuts": {
            "quality_cut": _num(quality_cut),
            "value_cut": _num(value_cut),
        },
        "definitions": DEFINITIONS,
    }
    for k in ("core_pct", "good_company_pct", "good_price_pct", "qv_pct", "median_pe", "median_pb"):
        a, b = out["low"].get(k), out["all"].get(k)
        out["low_vs_all"][k] = {
            "low": a, "all": b,
            "delta": round(a - b, 4) if (a is not None and b is not None) else None,
        }
    return out


def candidate_values(data_dir: Path, progress: pl.DataFrame, pool_symbols: list[str]) -> tuple[dict[str, dict], dict]:
    """页面用：返回候选 symbol→体检字段，以及当前候选池的汇总（不参与筛选/排序）。"""
    try:
        panel, as_of = snapshot_panel(data_dir, progress=progress, with_dd250=False)
    except (OSError, ValueError, pl.exceptions.PolarsError):
        return {}, {
            "available": False, "as_of": None, "quality_cut": None, "value_cut": None,
            "counts": None, "definitions": DEFINITIONS,
            "caveat": "财务/行情数据缺失，体检列暂不可用；不参与默认候选与排序。",
        }
    q_series = panel["quality_score"].drop_nulls()
    v_series = panel["value_score"].drop_nulls()
    quality_cut = q_series.quantile(QUALITY_CUT) if len(q_series) else None
    value_cut = v_series.quantile(VALUE_CUT) if len(v_series) else None
    available = bool(len(q_series) or len(v_series))
    want = {str(s).upper() for s in pool_symbols}
    fields: dict[str, dict] = {}
    for r in panel.filter(pl.col("symbol").is_in(list(want))).iter_rows(named=True):
        fields[str(r["symbol"])] = {
            "core": bool(r.get("core")),
            "good_company": bool(r.get("good_company")),
            "good_price": bool(r.get("good_price")),
            "qv": bool(r.get("qv")),
            "quality_score": _num(r.get("quality_score")),
            "value_score": _num(r.get("value_score")),
            "roe": _num(r.get("roe")),
            "pe_ttm": _num(r.get("pe_ttm")),
            "pb": _num(r.get("pb")),
            "fcf_yield": _num(r.get("fcf_yield")),
            "mcap_pct": _num(r.get("mcap_pct")),
            "rev_pct": _num(r.get("rev_pct")),
            "quality_cut": _num(quality_cut),
            "value_cut": _num(value_cut),
        }
    pool = panel.filter(pl.col("symbol").is_in(list(want)))
    counts = {
        "n_candidates": int(pool.height),
        "core": int(pool.filter(pl.col("core")).height),
        "good_company": int(pool.filter(pl.col("good_company")).height),
        "good_price": int(pool.filter(pl.col("good_price")).height),
        "qv": int(pool.filter(pl.col("qv")).height),
        "good_company_not_price": int(pool.filter(pl.col("good_company") & ~pl.col("good_price")).height),
    }
    return fields, {
        "available": available,
        "as_of": as_of.isoformat(),
        "quality_cut": _num(quality_cut),
        "value_cut": _num(value_cut),
        "counts": counts,
        "definitions": DEFINITIONS,
        "caveat": DEFINITIONS["caveat"],
    }
