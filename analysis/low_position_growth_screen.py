"""低位潜伏池 · 成长质量（growth-at-low）横截面体检（只读，不改页面/服务）。

问题：在 `/low-position` 当前候选池里，哪些标的满足「成长型的质量门槛 + 价格在低位」？
不是策略，不做预注册回测；输出候选与全部指标，供人工二次判断。

口径：
- 候选池：`app.services.low_position_value.snapshot_panel` 的 stage ∈ 三段、非 ST；
  叠加页面默认（非今日涨停、250 日回撤 ≥10%）与预注册基础条件（成交额 ≥1 亿）。
- 成长：TTM 营收同比、TTM 归母净利同比、年度营收 CAGR（2023→2025）、
  TTM 毛利率变化（对上年同期）、TTM 研发费用/营收。
- 质量：TTM 净利>0、TTM 经营现金流>0、权益>0、ROE(TTM)、经营现金流/净利、
  资产负债率、年度盈利。
- 估值：PE_TTM、PEG、PB、FCF 收益率、同行业估值分位(`value_score`)。
- 位置：`pct3y`（用 `change_pct` 连乘构造复权路径，近 750 交易日收盘位置的百分位，
  0=窗口最低、1=最高）、`dd250`、五态分段与 `gap_pp`。

用法（仓库根目录）：
    backend/.venv/Scripts/python.exe analysis/low_position_growth_screen.py
产出：`analysis/_low_position_growth_screen_result.json`
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import low_position_value as lpv  # noqa: E402

DATA = ROOT / "data"
OUT = ROOT / "analysis" / "_low_position_growth_screen_result.json"


def _ttm_statements() -> pl.DataFrame:
    """返回每个 (symbol, period_end) 的 TTM 营收/净利/毛利/研发，以及上年同期 TTM。"""
    inc = pl.read_parquet(
        DATA / "financials" / "income" / "part.parquet",
        columns=[
            "symbol", "period_end", "revenue", "operating_cost",
            "net_income_attributable", "rd_expense",
        ],
    )
    df = (
        inc.with_columns([
            pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            pl.col("period_end").str.to_date(),
        ])
        .filter(pl.col("period_end") >= pl.date(2020, 1, 1))
        .with_columns([
            pl.col("period_end").dt.year().alias("year"),
            pl.col("period_end").dt.month().alias("month"),
        ])
        .filter(pl.col("month").is_in([3, 6, 9, 12]))
        .sort(["symbol", "period_end"])
        .unique(subset=["symbol", "period_end"], keep="last")
    )
    ann = df.filter(pl.col("month") == 12).select([
        "symbol", "year",
        pl.col("revenue").alias("a_rev"),
        pl.col("operating_cost").alias("a_opcost"),
        pl.col("net_income_attributable").alias("a_ni"),
        pl.col("rd_expense").alias("a_rd"),
    ])
    prev = df.select([
        "symbol", "year", "month",
        pl.col("revenue").alias("p_rev"),
        pl.col("operating_cost").alias("p_opcost"),
        pl.col("net_income_attributable").alias("p_ni"),
        pl.col("rd_expense").alias("p_rd"),
    ]).with_columns((pl.col("year") + 1).alias("year"))
    d = (
        df.join(ann.with_columns((pl.col("year") + 1).alias("year")), on=["symbol", "year"], how="left")
        .join(prev, on=["symbol", "year", "month"], how="left")
    )

    def ttm(val: str, a: str, p: str) -> pl.Expr:
        return (
            pl.when(pl.col("month") == 12).then(pl.col(val))
            .otherwise(pl.col(val) + pl.col(a) - pl.col(p))
        )

    d = d.with_columns([
        ttm("revenue", "a_rev", "p_rev").alias("ttm_rev"),
        ttm("operating_cost", "a_opcost", "p_opcost").alias("ttm_opcost"),
        ttm("net_income_attributable", "a_ni", "p_ni").alias("ttm_ni"),
        ttm("rd_expense", "a_rd", "p_rd").alias("ttm_rd"),
    ])
    prior = d.select([
        "symbol", "year", "month",
        pl.col("ttm_rev").alias("prev_ttm_rev"),
        pl.col("ttm_opcost").alias("prev_ttm_opcost"),
        pl.col("ttm_ni").alias("prev_ttm_ni"),
    ]).with_columns((pl.col("year") + 1).alias("year"))
    d = d.join(prior, on=["symbol", "year", "month"], how="left")
    # 法定披露截止日（与 low_position_value 同口径）：主表按 known_date 对齐，
    # 不能用 period_end —— 面板里的 period_end 来自股本表，和财报期末不是一回事。
    d = d.with_columns(
        pl.when(pl.col("month") == 3).then(pl.date(pl.col("year"), 4, 30))
        .when(pl.col("month") == 6).then(pl.date(pl.col("year"), 8, 31))
        .when(pl.col("month") == 9).then(pl.date(pl.col("year"), 10, 31))
        .otherwise(pl.date(pl.col("year") + 1, 4, 30)).alias("known_date")
    )
    return d.sort(["symbol", "known_date", "period_end"]).unique(
        subset=["symbol", "known_date"], keep="last"
    ).select([
        "symbol", "period_end", "known_date", "ttm_rev", "ttm_opcost", "ttm_ni", "ttm_rd",
        "prev_ttm_rev", "prev_ttm_opcost", "prev_ttm_ni",
    ])


def _annual_growth() -> pl.DataFrame:
    inc = pl.read_parquet(
        DATA / "financials" / "income" / "part.parquet",
        columns=["symbol", "period_end", "revenue", "net_income_attributable"],
    )
    a = (
        inc.with_columns([
            pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            pl.col("period_end").str.to_date(),
        ])
        .filter(pl.col("period_end").dt.month() == 12)
        .with_columns(pl.col("period_end").dt.year().alias("year"))
        .unique(subset=["symbol", "year"], keep="last")
        .sort(["symbol", "year"])
    )
    piv = a.pivot(on="year", index="symbol", values=["revenue", "net_income_attributable"])
    out = pl.DataFrame({"symbol": piv["symbol"]})
    def get(prefix: str, year: int) -> pl.Expr:
        name = f"{prefix}_{year}"
        return piv[name] if name in piv.columns else pl.lit(None, dtype=pl.Float64)
    for y in (2021, 2022, 2023, 2024, 2025):
        out = out.with_columns(get("revenue", y).alias(f"rev_{y}"))
        out = out.with_columns(get("net_income_attributable", y).alias(f"ni_{y}"))

    def cagr(a_col: str, b_col: str, years: int) -> pl.Expr:
        return (
            pl.when((pl.col(a_col) > 0) & (pl.col(b_col) > 0))
            .then((pl.col(b_col) / pl.col(a_col)) ** (1.0 / years) - 1.0)
            .otherwise(None)
        )

    return out.with_columns([
        cagr("rev_2023", "rev_2025", 2).alias("rev_cagr_2y"),
        cagr("ni_2023", "ni_2025", 2).alias("ni_cagr_2y"),
        pl.when((pl.col("rev_2024") > 0) & (pl.col("rev_2025") > 0))
        .then(pl.col("rev_2025") / pl.col("rev_2024") - 1.0).otherwise(None).alias("rev_g_2025"),
        pl.when((pl.col("rev_2023") > 0) & (pl.col("rev_2024") > 0))
        .then(pl.col("rev_2024") / pl.col("rev_2023") - 1.0).otherwise(None).alias("rev_g_2024"),
    ])


def _price_percentile(symbols: list[str]) -> pl.DataFrame:
    docs = sorted((DATA / "kline_daily_enriched").glob("date=*/part.parquet"))
    files = [str(p) for p in docs[-750:]]
    df = (
        pl.scan_parquet(files)
        .select(["symbol", "date", "change_pct"])
        .collect()
        .with_columns(pl.col("symbol").cast(pl.Utf8).str.to_uppercase())
        .filter(pl.col("symbol").is_in(symbols))
        .sort(["symbol", "date"])
    )
    df = df.with_columns(
        (1.0 + pl.col("change_pct").fill_null(0.0)).cum_prod().over("symbol").alias("_idx")
    )
    # 250 日回撤用同一条复权路径（与页面 candidate.dd250 / 流水线 dd250 同口径，不用 raw_close）
    df = df.with_columns(
        pl.col("_idx").rolling_max(250, min_samples=60).over("symbol").alias("_hi250")
    ).with_columns(
        pl.when(pl.col("_hi250") > 0).then(pl.col("_idx") / pl.col("_hi250") - 1.0).otherwise(None).alias("dd250_adj")
    )
    n = pl.col("_idx").count().over("symbol")
    r = pl.col("_idx").rank("average").over("symbol")
    df = df.with_columns([
        ((r - 1.0) / (n - 1.0)).alias("pct3y"),
        n.alias("_n"),
    ])
    return (
        df.group_by("symbol")
        .agg([
            pl.col("pct3y").last(),
            pl.col("dd250_adj").last(),
            pl.col("_n").last(),
            pl.col("date").min().alias("pct_start"),
            pl.col("date").max().alias("pct_end"),
        ])
    )


def _quarterly_yoy(symbols: list[str]) -> pl.DataFrame:
    """最新单季（累计值差分）营收/净利同比——防止 TTM 增长被低基数或旧季度撑住。"""
    inc = pl.read_parquet(
        DATA / "financials" / "income" / "part.parquet",
        columns=["symbol", "period_end", "revenue", "net_income_attributable"],
    )
    df = (
        inc.with_columns([
            pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            pl.col("period_end").str.to_date(),
        ])
        .filter(pl.col("symbol").is_in(symbols))
        .with_columns([
            pl.col("period_end").dt.year().alias("year"),
            pl.col("period_end").dt.month().alias("month"),
        ])
        .filter(pl.col("month").is_in([3, 6, 9, 12]))
        .sort(["symbol", "period_end"])
        .unique(subset=["symbol", "period_end"], keep="last")
        .sort(["symbol", "period_end"])
    )
    df = df.with_columns([
        pl.when(pl.col("month") == 3).then(pl.col("revenue"))
        .otherwise(pl.col("revenue") - pl.col("revenue").shift(1).over("symbol")).alias("q_rev"),
        pl.when(pl.col("month") == 3).then(pl.col("net_income_attributable"))
        .otherwise(pl.col("net_income_attributable") - pl.col("net_income_attributable").shift(1).over("symbol"))
        .alias("q_ni"),
    ])
    prev = df.select([
        "symbol", "month", (pl.col("year") + 1).alias("year"),
        pl.col("q_rev").alias("q_rev_p"), pl.col("q_ni").alias("q_ni_p"),
    ])
    df = df.join(prev, on=["symbol", "year", "month"], how="left")
    df = df.with_columns([
        pl.when(pl.col("q_rev_p") > 0).then(pl.col("q_rev") / pl.col("q_rev_p") - 1.0).otherwise(None).alias("q_rev_yoy"),
        pl.when(pl.col("q_ni_p") > 0).then(pl.col("q_ni") / pl.col("q_ni_p") - 1.0).otherwise(None).alias("q_ni_yoy"),
    ]).sort(["symbol", "period_end"])
    return df.group_by("symbol").last().select([
        "symbol", pl.col("period_end").alias("q_period"), "q_rev", "q_ni", "q_rev_yoy", "q_ni_yoy",
    ])


def _round(v):
    if v is None:
        return None
    if isinstance(v, float):
        return round(v, 6) if math.isfinite(v) else None
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


def main() -> None:
    panel, as_of = lpv.snapshot_panel(DATA, with_dd250=True)
    ttm = _ttm_statements()
    ann = _annual_growth()

    df = (
        panel.join(ttm, on=["symbol", "known_date"], how="left")
        .join(ann, on="symbol", how="left")
        .with_columns([
            pl.when(pl.col("prev_ttm_rev") > 0)
            .then(pl.col("ttm_rev") / pl.col("prev_ttm_rev") - 1.0).otherwise(None).alias("rev_yoy_ttm"),
            pl.when(pl.col("prev_ttm_ni") > 0)
            .then(pl.col("ttm_ni") / pl.col("prev_ttm_ni") - 1.0).otherwise(None).alias("ni_yoy_ttm"),
            pl.when(pl.col("ttm_rev") > 0)
            .then(pl.col("ttm_rd") / pl.col("ttm_rev")).otherwise(None).alias("rd_ratio"),
            pl.when((pl.col("ttm_rev") > 0) & (pl.col("ttm_opcost").is_not_null()))
            .then((pl.col("ttm_rev") - pl.col("ttm_opcost")) / pl.col("ttm_rev")).otherwise(None).alias("gm_now"),
            pl.when((pl.col("prev_ttm_rev") > 0) & (pl.col("prev_ttm_opcost").is_not_null()))
            .then((pl.col("prev_ttm_rev") - pl.col("prev_ttm_opcost")) / pl.col("prev_ttm_rev"))
            .otherwise(None).alias("gm_prev"),
        ])
        .with_columns((pl.col("gm_now") - pl.col("gm_prev")).alias("gm_delta"))
    )
    pct = _price_percentile(df["symbol"].to_list())
    qy = _quarterly_yoy(df["symbol"].to_list())
    df = (
        df.drop("dd250")
        .join(pct, on="symbol", how="left")
        .join(qy, on="symbol", how="left")
        .with_columns([
            pl.col("dd250_adj").alias("dd250"),
            pl.when((pl.col("pe_ttm") > 0) & (pl.col("ni_yoy_ttm") > 0))
            .then(pl.col("pe_ttm") / (pl.col("ni_yoy_ttm") * 100.0)).otherwise(None).alias("peg"),
        ])
        .drop("dd250_adj")
    )

    # 低位池 + 页面默认（非涨停、回撤≥10%）+ 预注册基础（成交额≥1亿）
    df = df.with_columns(pl.col("stage").is_in(list(lpv.STAGES)).fill_null(False).alias("_in_low_pool"))
    low_pool = df.filter(pl.col("_in_low_pool") & (~pl.col("is_st")))
    base = low_pool.filter(
        (pl.col("boards") == 0) & (pl.col("amount") >= 1e8) & (pl.col("dd250") <= -0.10)
    )
    print(f"as_of={as_of} pool={low_pool.height} base(非涨停/额≥1亿/回撤≥10%)={base.height}")

    # 成长型门槛（定义固定，不调参；不含 pct3y）
    gates = (
        (pl.col("ttm_ni") > 0)
        & (pl.col("ttm_ocf") > 0)
        & (pl.col("total_equity") > 0)
        & (pl.col("annual_ni") > 0)
        & (pl.col("rev_yoy_ttm") >= 0.15)
        & (pl.col("ni_yoy_ttm") >= 0.15)
        & (pl.col("rev_cagr_2y") >= 0.10)
        & (pl.col("rev_g_2024") > 0)
        & (pl.col("rev_g_2025") > 0)
        & (pl.col("q_rev_yoy") >= 0.0)
        & (pl.col("q_ni_yoy") >= 0.0)
        & (pl.col("roe") >= 0.10)
        & (pl.col("ocf_ni") >= 0.7)
        & (pl.col("debt") <= 0.65)
        & (pl.col("gm_delta") >= -0.03)
        & (pl.col("pe_ttm") > 0)
        & (pl.col("pe_ttm") <= 50)
    )
    picked = base.filter(gates)
    print(f"growth gates -> {picked.height}")

    # 逐门槛漏斗（看哪一个最紧）
    steps = [
        ("利润>0 & 现金流>0 & 权益>0 & 年报盈利", (pl.col("ttm_ni") > 0) & (pl.col("ttm_ocf") > 0) & (pl.col("total_equity") > 0) & (pl.col("annual_ni") > 0)),
        ("+TTM营收同比>=15%", (pl.col("rev_yoy_ttm") >= 0.15)),
        ("+TTM净利同比>=15%", (pl.col("ni_yoy_ttm") >= 0.15)),
        ("+2023-25营收CAGR>=10%", (pl.col("rev_cagr_2y") >= 0.10)),
        ("+2024/2025营收正增长", (pl.col("rev_g_2024") > 0) & (pl.col("rev_g_2025") > 0)),
        ("+最新单季营收同比>=0", pl.col("q_rev_yoy") >= 0),
        ("+最新单季净利同比>=0", pl.col("q_ni_yoy") >= 0),
        ("+ROE>=10%", (pl.col("roe") >= 0.10)),
        ("+OCF/NI>=0.7", (pl.col("ocf_ni") >= 0.7)),
        ("+负债率<=65%", (pl.col("debt") <= 0.65)),
        ("+毛利率降幅<=3pp", (pl.col("gm_delta") >= -0.03)),
        ("+PE 0~50", (pl.col("pe_ttm") > 0) & (pl.col("pe_ttm") <= 50)),
    ]
    cur = base
    for label, expr in steps:
        cur = cur.filter(expr)
        print(f"  {label}: {cur.height}")

    # 闸门内的四因子横截面排序（组内百分位；样本小，只作展示/定性，不作统计推断）
    def _pr(col: str, reverse: bool = False) -> pl.Expr:
        r = pl.col(col).rank("average", descending=reverse)
        n = pl.col(col).count()
        return pl.when(pl.col(col).is_not_null()).then((r - 1.0) / (n - 1.0)).otherwise(None)

    ranked = picked.with_columns([
        pl.mean_horizontal([
            _pr("rev_yoy_ttm"), _pr("ni_yoy_ttm"), _pr("q_rev_yoy"), _pr("q_ni_yoy"), _pr("rev_cagr_2y"),
        ]).alias("growth_score"),
        pl.mean_horizontal([
            _pr("roe"), _pr("ocf_ni"), _pr("debt", reverse=True), _pr("gm_delta"),
        ]).alias("quality_sub"),
        pl.mean_horizontal([
            _pr("pe_ttm", reverse=True), _pr("peg", reverse=True), _pr("pb", reverse=True),
            _pr("fcf_yield"),
        ]).alias("value_sub"),
        pl.mean_horizontal([_pr("pct3y", reverse=True), _pr("dd250", reverse=True)]).alias("position_sub"),
    ]).with_columns(
        (0.35 * pl.col("growth_score") + 0.30 * pl.col("quality_sub")
         + 0.20 * pl.col("value_sub") + 0.15 * pl.col("position_sub")).alias("composite")
    ).sort("composite", descending=True)

    print("--- screened & ranked ---")
    for row in ranked.iter_rows(named=True):
        print(
            f"{row['symbol']} {row['current_name']} [{row['industry']}] stage={row['stage']} "
            f"composite={row['composite']:.2f} (G{row['growth_score']:.2f} Q{row['quality_sub']:.2f} "
            f"V{row['value_sub']:.2f} P{row['position_sub']:.2f}) "
            f"rev_yoy={row['rev_yoy_ttm']:.1%} ni_yoy={row['ni_yoy_ttm']:.1%} "
            f"q_rev={row['q_rev_yoy']:.1%} q_ni={row['q_ni_yoy']:.1%} "
            f"cagr2y={row['rev_cagr_2y']:.1%} roe={row['roe']:.1%} ocf/ni={row['ocf_ni']:.2f} "
            f"gm_d={row['gm_delta']*100:+.1f}pp rd={row['rd_ratio']*100 if row['rd_ratio'] is not None else float('nan'):.1f}% "
            f"pe={row['pe_ttm']:.1f} peg={row['peg']:.2f} pb={row['pb']:.2f} pct3y={row['pct3y']:.0%} "
            f"dd250={row['dd250']:.0%} mcap={row['mcap']/1e8:.0f}亿"
        )
    picked = ranked

    # 全市场同口径：不限低位池，直接找「成长质量闸门」并按位置分档
    allm = df.filter(
        (~pl.col("is_st")) & (pl.col("boards") == 0) & (pl.col("amount") >= 1e8)
    )
    all_picked = allm.filter(gates)
    all_lowprice = all_picked.filter(pl.col("pct3y") <= 0.30)
    all_lowprice_in_pool = all_lowprice.filter(pl.col("_in_low_pool"))
    all_drawdown = all_picked.filter(pl.col("dd250") <= -0.30)
    print("--- whole market ---")
    print(
        f"allm={allm.height} growth_gates={all_picked.height} "
        f"pct3y<=30%={all_lowprice.height} (其中低位池 {all_lowprice_in_pool.height}) "
        f"dd250<=-30%={all_drawdown.height}"
    )
    wcols = [
        "symbol", "current_name", "industry", "stage", "state", "gap_pp",
        "rev_yoy_ttm", "ni_yoy_ttm", "q_rev_yoy", "q_ni_yoy", "rev_cagr_2y",
        "roe", "ocf_ni", "debt", "gm_delta", "rd_ratio",
        "pe_ttm", "peg", "pb", "pct3y", "dd250", "amount", "mcap",
    ]
    for label, d in (("lowprice<=30%", all_lowprice), ("dd250<=-30%", all_drawdown)):
        for row in d.sort("pct3y").iter_rows(named=True):
            print(
                f"[{label}] {row['symbol']} {row['current_name']} [{row['industry']}] "
                f"stage={row['stage']} rev_yoy={row['rev_yoy_ttm']:.1%} ni_yoy={row['ni_yoy_ttm']:.1%} "
                f"cagr2y={row['rev_cagr_2y']:.1%} roe={row['roe']:.1%} pe={row['pe_ttm']:.1f} "
                f"pct3y={row['pct3y']:.0%} dd250={row['dd250']:.0%}"
            )

    cols = [
        "symbol", "current_name", "industry", "stage", "state", "gap_pp", "since", "date",
        "raw_close", "mcap", "amount", "turnover_rate", "boards",
        "rev_yoy_ttm", "ni_yoy_ttm", "rev_cagr_2y", "ni_cagr_2y", "rev_g_2024", "rev_g_2025",
        "q_period", "q_rev", "q_ni", "q_rev_yoy", "q_ni_yoy",
        "roe", "ocf_ni", "debt", "gm_now", "gm_prev", "gm_delta", "rd_ratio",
        "pe_ttm", "peg", "pb", "fcf_yield", "quality_score", "value_score",
        "good_company", "good_price", "core", "pct3y", "dd250", "known_date",
        "growth_score", "quality_sub", "value_sub", "position_sub", "composite",
    ]
    out = {
        "as_of": str(as_of),
        "generated_by": "analysis/low_position_growth_screen.py",
        "counts": {
            "low_pool": low_pool.height,
            "base": base.height,
            "growth_gates": picked.height,
            "market": allm.height,
            "market_growth_gates": all_picked.height,
            "market_pct3y_le30": all_lowprice.height,
            "market_pct3y_le30_in_low_pool": all_lowprice_in_pool.height,
            "market_dd250_le30": all_drawdown.height,
        },
        "market_lowprice": [
            {k: _round(r.get(k)) for k in wcols}
            for r in all_lowprice.sort("pct3y").iter_rows(named=True)
        ],
        "market_drawdown": [
            {k: _round(r.get(k)) for k in wcols}
            for r in all_drawdown.sort("dd250").iter_rows(named=True)
        ],
        "gates": "非ST; 非涨停; 成交额>=1亿; dd250<=-10%; TTM净利>0; TTM经营现金流>0; 权益>0; 最新年报净利>0; TTM营收同比>=15%; TTM净利同比>=15%; 2023->2025营收CAGR>=10%; 2024/2025营收正增长; 最新单季营收同比>=0; 最新单季净利同比>=0; ROE>=10%; OCF/NI>=0.7; 负债率<=65%; 毛利率同比降幅<=3pp; PE_TTM 0~50。排序 composite=0.35*growth+0.30*quality+0.20*value+0.15*position（闸门内百分位，样本小，仅展示）",
        "picked": [
            {k: _round(r.get(k)) for k in cols}
            for r in picked.sort("rev_cagr_2y", descending=True).iter_rows(named=True)
        ],
        "pool_cols": cols,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote", OUT)
    base.select([c for c in cols if c in base.columns]).write_parquet(
        OUT.with_suffix(".parquet")
    )


if __name__ == "__main__":
    main()
