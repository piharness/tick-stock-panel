"""低位潜伏 · 「成长质量 × 估值 × 位置 × 状态」观察流水线。

回答的是页面的核心问题：**怎样在低位里找到一只类似比亚迪那种成长型、且价格还没有透支的股票？**

这条流水线分四层，全部固定阈值（版本见 `VERSION` / `config_hash`）：

1. **成长质量闸门**（硬门槛）：TTM 营收/净利同比 ≥15%、最新单季同比 ≥0、两年营收 CAGR ≥10%、
   最近两个年报营收均正增长、TTM 净利/经营现金流>0、权益>0、年报盈利、ROE ≥10%、
   经营现金流/净利 ≥0.7、资产负债率 ≤65%、毛利率同比降幅 ≤3pp、PE_TTM 0~50。
2. **估值**（组内排序）：低 PE / 低 PEG / 低 PB / 高 FCF 收益率。
3. **位置**（组内排序）：低 3 年价格分位 `pct3y`、深回撤 `dd250`。
4. **状态**：低位三段（左侧临界/底部早段/确认前夜）之一；`gap_pp` 是状态出口距离，不是收益预测。

`composite = 0.35×成长 + 0.30×质量 + 0.20×估值 + 0.15×位置`，都在**闸门内**做组内百分位；
观察清单 = 闸门内按 composite 降序，取前 3 个行业互不重复的标的（`WATCH_N = 3`；同行业跳过）。

口径与 `analysis/low_position_growth_screen.py` / `_growth_at_low_replay.py` 一致：
- 财务按法定披露截止日 `known_date` 合成 TTM，不使用错位的 `announce_date`；
- 价格分位用 `kline_daily` 复权收盘（`close × 累积 ex_factor`）的近 750 交易日排名；
- 位置只用当日及以前数据；页面的 `dd250` 来自 `snapshot_panel(with_dd250=True)`；
- 本模块只产出观察清单与可失效条件，**不输出买入判定**；预注册检验结果由脚本写入产物。

产物（`data/low_position/growth.json`）：盘后 reconciler 调 `refresh_snapshot()` 日更当前截面 +
跟踪（预注册保持冻结）；`backend/scripts/low_position_growth.py` 用于手动全量重跑（含预注册回放）
或版本/口径切换。文件含 `funnel`（漏斗）、`screened`（闸门内全部）、`watchlist`（前 3 个行业互不重复的标的）、
`template`（比亚迪对照）、`prereg`（预注册检验）、`tracking`（观察记录，来自 `growth_track.json`）。
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

from app.services import low_position_value as lpv
from app.services.fs_utils import atomic_write_text

STAGES: tuple[str, ...] = lpv.STAGES  # dt_ready / bf_early / bf_ready
VERSION = "growth-low-v1-20261218"
PREREG_DOC = "docs/low-position-growth-prereg-20261218.md"
TEMPLATE_SYMBOL = "002594.SZ"  # 比亚迪：用户提问里的成长模板
WATCH_N = 3
REVIEW_HORIZON = 60  # 交易日
COST_BASE = 0.002
COST_STRESS = 0.003

LIMITS: dict[str, float] = {
    "rev_yoy_min": 0.15,
    "ni_yoy_min": 0.15,
    "rev_cagr_min": 0.10,
    "quarter_min": 0.0,
    "roe_min": 0.10,
    "ocf_ni_min": 0.7,
    "debt_max": 0.65,
    "gm_delta_min": -0.03,
    "pe_max": 50.0,
    "amount_min": 1e8,
    "dd250_max": -0.10,
    "pct3y_strict": 0.30,
    # 跟踪阶段的失效线
    "pe_invalidate": 35.0,
    "ni_invalidate_min": 0.0,
}
WEIGHTS: dict[str, float] = {"growth": 0.35, "quality": 0.30, "value": 0.20, "position": 0.15}

FUNNEL_STEPS: tuple[tuple[str, str, str], ...] = (
    ("pool", "低位池", "三段、非 ST"),
    ("tradeable", "可交易", "非涨停 · 回撤≥10% · 成交额≥1亿"),
    ("profitable", "盈利 + 现金流", "TTM 净利>0 · 经营现金流>0 · 权益>0 · 年报盈利"),
    ("rev_growth", "成长 · 营收", "TTM 营收同比 ≥15%"),
    ("ni_growth", "成长 · 净利", "TTM 净利同比 ≥15%"),
    ("cagr", "成长 · 持续", "两年营收 CAGR ≥10%"),
    ("annual", "年报连增", "最近两个年报营收均正增长"),
    ("quarter", "最新单季", "单季营收/净利同比 ≥0"),
    ("quality", "质量", "ROE≥10% · OCF/NI≥0.7 · 负债率≤65%"),
    ("margin", "毛利率", "TTM 毛利率同比降幅 ≤3pp"),
    ("value", "估值上限", "PE_TTM 0~50"),
)

GATES_META: tuple[dict[str, str], ...] = (
    {"key": "growth", "label": "成长", "rule": "TTM 营收/净利同比 ≥15% · 最新单季同比 ≥0 · 两年营收 CAGR ≥10% · 最近两个年报营收均正增长"},
    {"key": "quality", "label": "质量", "rule": "TTM 净利/经营现金流>0 · 权益>0 · 年报盈利 · ROE≥10% · OCF/NI≥0.7 · 负债率≤65% · 毛利率降幅≤3pp"},
    {"key": "value", "label": "估值", "rule": "PE_TTM 0~50；组内按低 PE/PEG/PB、高 FCF 收益率排序"},
    {"key": "position", "label": "位置", "rule": "低位池 + 250日回撤≥10%（复权）；组内按低 pct3y、深回撤排序；3年低位= pct3y≤30%（只标注，不参与入选）"},
    {"key": "state", "label": "状态", "rule": "低位三段之一（左侧临界/底部早段/确认前夜）；gap_pp 是状态出口距离，不是收益预测"},
)

_EMPTY_TRACK: dict[str, Any] = {"version": 1, "config_hash": "", "entries": []}

SNAPSHOT_CAVEAT = (
    "观察清单 = 闸门内按 composite 降序取前 3 个行业互不重复的标的；它是可失效、可预注册检验的观察名单，"
    "不是买入判定。预注册检验未通过前，页面只展示跟踪与失效条件，不接策略/监控。"
)

# 页面下发字段（screened / watchlist 共用）
_SCREEN_FIELDS: tuple[str, ...] = (
    "rank", "symbol", "name", "industry", "stage", "state", "gap_pp", "confirm_rise", "low_ref",
    "since", "age_days", "price", "mcap", "amount",
    "rev_yoy", "ni_yoy", "rev_cagr_2y", "q_rev_yoy", "q_ni_yoy",
    "roe", "ocf_ni", "debt", "gm_delta", "rd_ratio",
    "pe_ttm", "peg", "pb", "fcf_yield", "pct3y", "dd250",
    "quality_score", "value_score", "core", "good_company", "good_price",
    "composite", "growth_score", "quality_sub", "value_sub", "position_sub", "strict",
)


def config_hash() -> str:
    payload = json.dumps(
        {
            "version": VERSION,
            "limits": LIMITS,
            "weights": WEIGHTS,
            "watch_n": WATCH_N,
            "universe": "low-position stages dt_ready/bf_early/bf_ready, non-ST, non-limit-up, dd250<=-10%, amount>=1e8",
        },
        sort_keys=True, ensure_ascii=False,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _num(v: Any) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _round(v: Any) -> Any:
    if v is None or isinstance(v, bool):
        return v
    if hasattr(v, "item"):
        v = v.item()
    if isinstance(v, float):
        return round(v, 6) if math.isfinite(v) else None
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


# ------------------------------------------------------------------ 价格与财务输入


def load_adj_prices(data_dir: Path, start: str = "2020-01") -> pl.DataFrame:
    """`kline_daily` 复权价：close/open × 累积 ex_factor；返回 symbol,date,adj_close,adj_open,amount。"""
    dirs = [
        d for d in sorted((data_dir / "kline_daily").glob("date=*"))
        if d.name.split("=", 1)[1] >= start
    ]
    files = [str(d / "*.parquet") for d in dirs]
    k = (
        pl.scan_parquet(files, extra_columns="ignore")
        .select(["symbol", "date", "close", "open"])
        .sort("date")
        .unique(subset=["symbol", "date"], keep="first")
        .collect()
        .with_columns(pl.col("symbol").cast(pl.Utf8).str.to_uppercase())
    )
    adj = pl.read_parquet(
        data_dir / "adj_factor" / "all.parquet",
        columns=["symbol", "trade_date", "ex_factor"],
    ).rename({"trade_date": "date"})
    k = (
        k.join(adj, on=["symbol", "date"], how="left")
        .with_columns(pl.col("ex_factor").fill_null(1.0))
        .sort(["symbol", "date"])
        .with_columns(pl.col("ex_factor").cum_prod().over("symbol").alias("cumf"))
        .with_columns([
            (pl.col("close") * pl.col("cumf")).alias("adj_close"),
            (pl.col("open") * pl.col("cumf")).alias("adj_open"),
            pl.col("close").alias("raw_close"),
        ])
        .filter(pl.col("adj_close") > 0)
    )
    return k.select(["symbol", "date", "adj_close", "adj_open", "raw_close"])


def add_quarterly_direction(q: pl.DataFrame) -> pl.DataFrame:
    """给单季财务帧补「盈利方向」：毛利率同比、连续改善季数、净利/营收同比加速度。

    输入含 symbol / period_end / year / month / q_rev / q_ni / q_opcost / q_rev_yoy / q_ni_yoy；
    只用已经实现的季度值，不引用未来期。累计值差分沿用 `load_growth_inputs` 既有口径。
    """
    out = q.with_columns([
        pl.when((pl.col("q_rev") > 0) & pl.col("q_opcost").is_not_null())
        .then(1.0 - pl.col("q_opcost") / pl.col("q_rev")).otherwise(None).alias("q_gm"),
    ])
    prev_year = out.select([
        "symbol", "month", (pl.col("year") + 1).alias("year"),
        pl.col("q_gm").alias("_q_gm_prev"),
    ])
    out = out.join(prev_year, on=["symbol", "month", "year"], how="left").with_columns(
        (pl.col("q_gm") - pl.col("_q_gm_prev")).alias("q_gm_yoy")
    )
    out = out.with_columns(
        (pl.col("year") * 4 + (pl.col("month") / 3).cast(pl.Int32) - 1).alias("_qidx")
    ).sort(["symbol", "_qidx"])
    out = out.with_columns([
        pl.col("q_ni_yoy").shift(1).over("symbol").alias("_q_ni_yoy_prev"),
        pl.col("q_rev_yoy").shift(1).over("symbol").alias("_q_rev_yoy_prev"),
        pl.col("_qidx").shift(1).over("symbol").alias("_qidx_prev"),
    ])
    adjacent = pl.col("_qidx") - pl.col("_qidx_prev") == 1
    out = out.with_columns([
        pl.when(adjacent).then(pl.col("q_ni_yoy") - pl.col("_q_ni_yoy_prev")).otherwise(None).alias("ni_accel"),
        pl.when(adjacent).then(pl.col("q_rev_yoy") - pl.col("_q_rev_yoy_prev")).otherwise(None).alias("rev_accel"),
        ((pl.col("q_gm_yoy") > 0).fill_null(False) & adjacent).alias("_gm_up"),
    ])
    # 连续改善季数：每个 symbol 内以非改善/非相邻季度为界重新计数。
    out = out.with_columns(
        (~pl.col("_gm_up")).cast(pl.Int64).cum_sum().over("symbol").alias("_gm_reset")
    ).with_columns(
        pl.col("_gm_up").cast(pl.Int64).cum_sum().over(["symbol", "_gm_reset"]).alias("gm_streak")
    )
    return out.drop([
        "_q_gm_prev", "_qidx", "_qidx_prev", "_q_ni_yoy_prev", "_q_rev_yoy_prev",
        "_gm_up", "_gm_reset",
    ])


def load_growth_inputs(data_dir: Path) -> dict[str, pl.DataFrame]:
    """扩展财务表（与 `low_position_value.load_statements` 同 TTM 口径，另加所需字段）。

    返回 fund / annual / quarterly / shares 四张表；每行都带 `known_date`（法定披露截止日）。
    """
    inc = pl.read_parquet(
        data_dir / "financials" / "income" / "part.parquet",
        columns=["symbol", "period_end", "revenue", "operating_cost", "net_income_attributable", "rd_expense"],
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
            .filter(pl.col("period_end") >= pl.date(2019, 1, 1))
            .with_columns([
                pl.col("period_end").dt.year().alias("year"),
                pl.col("period_end").dt.month().alias("month"),
            ])
            .filter(pl.col("month").is_in([3, 6, 9, 12]))
            .sort(["symbol", "period_end"])
            .unique(subset=["symbol", "period_end"], keep="last")
            .sort(["symbol", "period_end"])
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
        pl.col("rd_expense").alias("a_rd"),
    ])
    prevq = df.select([
        "symbol", "year", "month",
        pl.col("revenue").alias("p_rev"),
        pl.col("operating_cost").alias("p_opcost"),
        pl.col("net_income_attributable").alias("p_ni"),
        pl.col("net_operating_cash_flow").alias("p_ocf"),
        pl.col("capex").alias("p_capex"),
        pl.col("rd_expense").alias("p_rd"),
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
        ttm("rd_expense", "a_rd", "p_rd").alias("ttm_rd"),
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
        pl.when(pl.col("prev_ttm_rev") > 0).then(pl.col("ttm_rev") / pl.col("prev_ttm_rev") - 1.0)
        .otherwise(None).alias("rev_yoy"),
        pl.when(pl.col("prev_ttm_ni") > 0).then(pl.col("ttm_ni") / pl.col("prev_ttm_ni") - 1.0)
        .otherwise(None).alias("ni_yoy"),
        pl.when(pl.col("total_equity") > 0).then(pl.col("ttm_ni") / pl.col("total_equity"))
        .otherwise(None).alias("roe"),
        pl.when(pl.col("ttm_ni") > 0).then(pl.col("ttm_ocf") / pl.col("ttm_ni"))
        .otherwise(None).alias("ocf_ni"),
        pl.when(pl.col("total_assets") > 0).then(pl.col("total_liabilities") / pl.col("total_assets"))
        .otherwise(None).alias("debt"),
        pl.when(pl.col("ttm_rev") > 0).then(pl.col("ttm_rd") / pl.col("ttm_rev"))
        .otherwise(None).alias("rd_ratio"),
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
            "symbol", "known_date", "ttm_rev", "ttm_ni", "ttm_ocf", "ttm_capex",
            "total_assets", "total_liabilities", "total_equity",
            "roe", "gm", "gm_delta", "ocf_ni", "debt", "rev_yoy", "ni_yoy", "rd_ratio",
        ])
        .sort(["symbol", "known_date"])
    )

    # 年度：最近两个年报增速 + 两年 CAGR（只用 t 日及以前已知的年报）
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
        "symbol", "known_date", "year", "ann_rev", "ann_ni",
        "ann_rev_yoy", "ann_rev_yoy_prev", "ann_rev_cagr2",
    ]).sort(["symbol", "known_date"])

    # 单季同比：累计值差分后与上年同季比较；known_date 用法定披露截止日
    q = (
        df.sort(["symbol", "period_end"])
        .with_columns([
            pl.when(pl.col("month") == 3).then(pl.col("revenue"))
            .otherwise(pl.col("revenue") - pl.col("revenue").shift(1).over("symbol")).alias("q_rev"),
            pl.when(pl.col("month") == 3).then(pl.col("net_income_attributable"))
            .otherwise(pl.col("net_income_attributable") - pl.col("net_income_attributable").shift(1).over("symbol"))
            .alias("q_ni"),
            pl.when(pl.col("month") == 3).then(pl.col("operating_cost"))
            .otherwise(pl.col("operating_cost") - pl.col("operating_cost").shift(1).over("symbol"))
            .alias("q_opcost"),
        ])
    )
    q_prev = q.select([
        "symbol", "month", (pl.col("year") + 1).alias("year"),
        pl.col("q_rev").alias("q_rev_p"), pl.col("q_ni").alias("q_ni_p"),
    ])
    q = q.join(q_prev, on=["symbol", "year", "month"], how="left").with_columns([
        pl.when(pl.col("q_rev_p") > 0).then(pl.col("q_rev") / pl.col("q_rev_p") - 1.0)
        .otherwise(None).alias("q_rev_yoy"),
        pl.when(pl.col("q_ni_p") > 0).then(pl.col("q_ni") / pl.col("q_ni_p") - 1.0)
        .otherwise(None).alias("q_ni_yoy"),
    ])
    q = add_quarterly_direction(q)
    quarterly = (
        q.sort(["symbol", "known_date"]).unique(subset=["symbol", "known_date"], keep="last")
        .select([
            "symbol", "known_date", "period_end",
            "q_rev_yoy", "q_ni_yoy",
            "q_gm", "q_gm_yoy", "gm_streak", "ni_accel", "rev_accel",
        ])
        .sort(["symbol", "known_date"])
    )
    shares = lpv.load_shares(data_dir).select(["symbol", "period_end", "total_shares"]).sort(["symbol", "period_end"])
    return {"fund": fund, "annual": a, "quarterly": quarterly, "shares": shares}


def price_percentile_3y(prices: pl.DataFrame, as_of: date) -> pl.DataFrame:
    """近 750 交易日复权收盘分位（0=窗口最低，1=最高）；≥500 个有效值才给值。"""
    p = (
        prices.filter(pl.col("date") <= as_of)
        .sort(["symbol", "date"])
        .with_columns([
            pl.col("adj_close").rolling_rank(750, min_samples=500).over("symbol").alias("_r"),
            pl.col("adj_close").is_not_null().cast(pl.Int64)
            .rolling_sum(750, min_samples=1).over("symbol").alias("_n"),
        ])
        .with_columns(
            pl.when(pl.col("_n") >= 500)
            .then((pl.col("_r") - 1.0) / (pl.col("_n") - 1.0))
            .otherwise(None)
            .alias("pct3y")
        )
        .sort(["symbol", "date"])
    )
    return p.group_by("symbol").last().select(["symbol", "pct3y"])


def gate_expr() -> pl.Expr:
    """成长质量硬门槛（统一列名；快照与历史回放共用）。"""
    lim = LIMITS
    return (
        (pl.col("ttm_ni") > 0)
        & (pl.col("ttm_ocf") > 0)
        & (pl.col("total_equity") > 0)
        & (pl.col("annual_ni") > 0)
        & (pl.col("rev_yoy") >= lim["rev_yoy_min"])
        & (pl.col("ni_yoy") >= lim["ni_yoy_min"])
        & (pl.col("rev_cagr_2y") >= lim["rev_cagr_min"])
        & (pl.col("rev_g_latest") > 0)
        & (pl.col("rev_g_prior") > 0)
        & (pl.col("q_rev_yoy") >= lim["quarter_min"])
        & (pl.col("q_ni_yoy") >= lim["quarter_min"])
        & (pl.col("roe") >= lim["roe_min"])
        & (pl.col("ocf_ni") >= lim["ocf_ni_min"])
        & (pl.col("debt") <= lim["debt_max"])
        & (pl.col("gm_delta") >= lim["gm_delta_min"])
        & (pl.col("pe_ttm") > 0)
        & (pl.col("pe_ttm") <= lim["pe_max"])
    ).fill_null(False)


def _pct(col: str, invert: bool = False) -> pl.Expr:
    """组内百分位：越大越好；invert=True 表示原值越小越好（如 PE、pct3y）。"""
    r = pl.col(col).rank("average", descending=invert)
    n = pl.col(col).is_not_null().sum()
    return (
        pl.when(pl.col(col).is_not_null() & (n > 1))
        .then((r - 1.0) / (n - 1.0))
        .otherwise(None)
    )


def add_composite(df: pl.DataFrame) -> pl.DataFrame:
    """在闸门内加四因子分值；只依赖统一列名（快照与回放共用）。"""
    df = df.with_columns([
        pl.when((pl.col("pe_ttm") > 0) & (pl.col("ni_yoy") > 0))
        .then(pl.col("pe_ttm") / (pl.col("ni_yoy") * 100.0)).otherwise(None).alias("peg"),
        pl.when((pl.col("mcap") > 0) & (pl.col("total_equity") > 0))
        .then(pl.col("mcap") / pl.col("total_equity")).otherwise(None).alias("pb"),
        pl.when((pl.col("mcap") > 0) & (pl.col("ttm_ocf") - pl.col("ttm_capex")).is_not_null())
        .then((pl.col("ttm_ocf") - pl.col("ttm_capex")) / pl.col("mcap")).otherwise(None).alias("fcf_yield"),
    ])
    growth = pl.mean_horizontal([
        _pct("rev_yoy"), _pct("ni_yoy"), _pct("q_rev_yoy"), _pct("q_ni_yoy"), _pct("rev_cagr_2y"),
    ])
    quality = pl.mean_horizontal([_pct("roe"), _pct("ocf_ni"), _pct("debt", True), _pct("gm_delta")])
    value = pl.mean_horizontal([
        _pct("pe_ttm", True), _pct("peg", True), _pct("pb", True), _pct("fcf_yield"),
    ])
    position = pl.mean_horizontal([_pct("pct3y", True), _pct("dd250", True)])
    df = df.with_columns([
        growth.fill_null(0.0).alias("growth_score"),
        quality.fill_null(0.0).alias("quality_sub"),
        value.fill_null(0.0).alias("value_sub"),
        position.fill_null(0.0).alias("position_sub"),
    ])
    return df.with_columns(
        (
            WEIGHTS["growth"] * pl.col("growth_score")
            + WEIGHTS["quality"] * pl.col("quality_sub")
            + WEIGHTS["value"] * pl.col("value_sub")
            + WEIGHTS["position"] * pl.col("position_sub")
        ).alias("composite")
    ).sort(["composite", "symbol"], descending=[True, False])


def _with_bounce(df: pl.DataFrame) -> pl.DataFrame:
    """由 gap_pp 反推前低参考价与本段确认所需涨幅（与 low_position 的 bounce 同口径）。"""
    theta = 0.25
    band = 0.10
    bounce = (
        pl.when(pl.col("state") == "bottom_forming").then(theta - pl.col("gap_pp") / 100.0)
        .when(pl.col("state") == "downtrend").then(band - pl.col("gap_pp") / 100.0)
        .otherwise(None)
    )
    target = pl.when(pl.col("state") == "bottom_forming").then(pl.lit(theta)).otherwise(pl.lit(band))
    return df.with_columns([
        bounce.alias("_bounce"),
    ]).with_columns([
        pl.when((pl.col("_bounce") >= 0) & (pl.col("price") > 0))
        .then(pl.col("price") / (1.0 + pl.col("_bounce"))).otherwise(None).alias("low_ref"),
        pl.when((pl.col("_bounce") >= 0) & (pl.col("gap_pp") > 0))
        .then((1.0 + target) / (1.0 + pl.col("_bounce")) - 1.0).otherwise(None).alias("confirm_rise"),
    ]).drop("_bounce")


# ------------------------------------------------------------------ 当前截面


def _pick(df: pl.DataFrame, fields: tuple[str, ...]) -> list[dict]:
    return [{k: _round(r.get(k)) for k in fields} for r in df.iter_rows(named=True)]


def _funnel_counts(low_pool: pl.DataFrame, tradeable: pl.DataFrame) -> list[dict]:
    steps = tradeable
    counts: list[dict] = [
        {"key": "pool", "label": "低位池", "n": int(low_pool.height), "note": FUNNEL_STEPS[0][2]},
        {"key": "tradeable", "label": "可交易", "n": int(tradeable.height), "note": FUNNEL_STEPS[1][2]},
    ]
    checks = [
        ("profitable", (pl.col("ttm_ni") > 0) & (pl.col("ttm_ocf") > 0) & (pl.col("total_equity") > 0) & (pl.col("annual_ni") > 0)),
        ("rev_growth", pl.col("rev_yoy") >= LIMITS["rev_yoy_min"]),
        ("ni_growth", pl.col("ni_yoy") >= LIMITS["ni_yoy_min"]),
        ("cagr", pl.col("rev_cagr_2y") >= LIMITS["rev_cagr_min"]),
        ("annual", (pl.col("rev_g_latest") > 0) & (pl.col("rev_g_prior") > 0)),
        ("quarter", (pl.col("q_rev_yoy") >= LIMITS["quarter_min"]) & (pl.col("q_ni_yoy") >= LIMITS["quarter_min"])),
        ("quality", (pl.col("roe") >= LIMITS["roe_min"]) & (pl.col("ocf_ni") >= LIMITS["ocf_ni_min"]) & (pl.col("debt") <= LIMITS["debt_max"])),
        ("margin", pl.col("gm_delta") >= LIMITS["gm_delta_min"]),
        ("value", (pl.col("pe_ttm") > 0) & (pl.col("pe_ttm") <= LIMITS["pe_max"])),
    ]
    for i, (key, expr) in enumerate(checks, start=2):
        steps = steps.filter(expr.fill_null(False))
        counts.append({"key": key, "label": FUNNEL_STEPS[i][1], "n": int(steps.height), "note": FUNNEL_STEPS[i][2]})
    return counts


def dd250_from_adjusted(prices: pl.DataFrame, as_of: date) -> pl.DataFrame:
    """距 250 日最高**复权**收盘的回撤（与页面 candidate.dd250 同口径：近 250 交易日、≥60 样本）。

    不用 `low_position_value.snapshot_panel(with_dd250=True)` 的 dd250：那里用 raw_close，
    与页面「前复权收盘」口径不一致（有大额分红/拆股的标的会差很多，如海通发展）。
    """
    p = (
        prices.filter(pl.col("date") <= as_of)
        .sort(["symbol", "date"])
        .with_columns(
            pl.col("adj_close").rolling_max(250, min_samples=60).over("symbol").alias("_hi250")
        )
        .with_columns(
            pl.when(pl.col("_hi250") > 0)
            .then(pl.col("adj_close") / pl.col("_hi250") - 1.0)
            .otherwise(None)
            .alias("dd250")
        )
        .sort(["symbol", "date"])
    )
    return p.group_by("symbol").last().select(["symbol", "dd250"])


def _template(df: pl.DataFrame) -> dict | None:
    sub = df.filter(pl.col("symbol") == TEMPLATE_SYMBOL)
    if sub.is_empty():
        return None
    r = sub.to_dicts()[0]
    return {
        "symbol": TEMPLATE_SYMBOL,
        "name": r.get("name") or "比亚迪",
        "state": r.get("state"),
        "stage": r.get("stage"),
        "gap_pp": _round(r.get("gap_pp")),
        "rev_yoy": _round(r.get("rev_yoy")),
        "ni_yoy": _round(r.get("ni_yoy")),
        "pe_ttm": _round(r.get("pe_ttm")),
        "pb": _round(r.get("pb")),
        "roe": _round(r.get("roe")),
        "pct3y": _round(r.get("pct3y")),
        "dd250": _round(r.get("dd250")),
        "in_low_pool": bool(r.get("_in_low_pool")),
        "passes_gates": bool(r.get("_passes_gates")),
    }


def build_snapshot(data_dir: Path) -> tuple[dict, pl.DataFrame]:
    """当前截面：漏斗 + 闸门内名单 + 观察清单 + 比亚迪模板。返回 (snapshot, 含全部指标的 df)。"""
    panel, as_of = lpv.snapshot_panel(data_dir, with_dd250=True)
    as_of_d = date.fromisoformat(str(as_of))
    inputs = load_growth_inputs(data_dir)
    prices = load_adj_prices(data_dir, start=f"{as_of_d.year - 3}-01")
    pct = price_percentile_3y(prices, as_of_d)
    dd = dd250_from_adjusted(prices, as_of_d)

    base = panel.select("symbol").with_columns(pl.lit(as_of_d).cast(pl.Date).alias("_asof"))
    base = base.sort(["symbol", "_asof"])
    f = base.join_asof(
        inputs["fund"].sort(["symbol", "known_date"]),
        left_on="_asof", right_on="known_date", by="symbol", strategy="backward",
    ).select(["symbol", "ni_yoy", "gm_delta", "rd_ratio"])
    a = base.join_asof(
        inputs["annual"].sort(["symbol", "known_date"]),
        left_on="_asof", right_on="known_date", by="symbol", strategy="backward",
    ).select([
        "symbol",
        pl.col("ann_rev_cagr2").alias("rev_cagr_2y"),
        pl.col("ann_rev_yoy").alias("rev_g_latest"),
        pl.col("ann_rev_yoy_prev").alias("rev_g_prior"),
    ])
    q = base.join_asof(
        inputs["quarterly"].sort(["symbol", "known_date"]),
        left_on="_asof", right_on="known_date", by="symbol", strategy="backward",
    ).select([
        "symbol", "q_rev_yoy", "q_ni_yoy",
        "q_gm", "q_gm_yoy", "gm_streak", "ni_accel", "rev_accel", "period_end",
    ])

    df = (
        panel.drop("dd250")
        .join(f, on="symbol", how="left")
        .join(a, on="symbol", how="left")
        .join(q, on="symbol", how="left")
        .join(pct, on="symbol", how="left")
        .join(dd, on="symbol", how="left")
        .with_columns(pl.col("raw_close").alias("price"))
    )
    df = df.with_columns([
        pl.col("stage").is_in(list(STAGES)).fill_null(False).alias("_in_low_pool"),
        pl.lit(False).alias("_passes_gates"),
    ])
    gate = gate_expr()
    df = df.with_columns(gate.alias("_passes_gates"))

    # 状态年龄（交易日）
    state_dates = []
    try:
        hist = pl.read_parquet(data_dir / "stock_state_history.parquet", columns=["date"])
        state_dates = sorted(hist["date"].to_list())
    except (OSError, pl.exceptions.PolarsError):
        state_dates = []
    as_of_idx = 0
    for i, d in enumerate(state_dates):
        if str(d) <= str(as_of):
            as_of_idx = i
    since_map = {}
    try:
        prog = pl.read_parquet(data_dir / "stock_state_progress.parquet", columns=["symbol", "since"])
        since_map = {str(r["symbol"]).upper(): r["since"] for r in prog.iter_rows(named=True)}
    except (OSError, pl.exceptions.PolarsError):
        since_map = {}
    import bisect

    def _age(sym: str) -> tuple[str | None, int | None]:
        s = since_map.get(sym)
        if not s or not state_dates:
            return s, None
        si = bisect.bisect_left(state_dates, date.fromisoformat(str(s)))
        return str(s), max(0, as_of_idx - si) if si < len(state_dates) else None

    df = df.with_columns(
        pl.col("symbol").map_elements(lambda s: _age(str(s))[0], return_dtype=pl.String).alias("since"),
        pl.col("symbol").map_elements(lambda s: _age(str(s))[1], return_dtype=pl.Int64).alias("age_days"),
    )
    name_expr = (
        pl.coalesce([pl.col("current_name"), pl.col("name")]).alias("name")
        if "current_name" in df.columns else pl.col("name")
    )
    df = df.with_columns(name_expr)
    df = _with_bounce(df)

    low_pool = df.filter(pl.col("_in_low_pool") & (~pl.col("is_st")))
    tradeable = low_pool.filter(
        (pl.col("boards") == 0)
        & (pl.col("amount") >= LIMITS["amount_min"])
        & (pl.col("dd250") <= LIMITS["dd250_max"])
    )
    funnel = _funnel_counts(low_pool, tradeable)
    gated = tradeable.filter(gate).filter(pl.col("ttm_ni") > 0)  # gate 已含；保留以防表达式变化
    gated = add_composite(gated).with_row_index("rank", offset=1)
    gated = gated.with_columns(
        (pl.col("pct3y") <= LIMITS["pct3y_strict"]).fill_null(False).alias("strict")
    )

    seen: set[str] = set()
    watch_rows: list[dict] = []
    for r in gated.iter_rows(named=True):
        ind = r.get("industry") or "未分类"
        if ind in seen:
            continue
        seen.add(ind)
        watch_rows.append(r)
        if len(watch_rows) == WATCH_N:
            break
    watch = pl.DataFrame(watch_rows, schema=gated.schema) if watch_rows else gated.head(0)

    screen_fields = tuple(c for c in _SCREEN_FIELDS if c in gated.columns)
    watch_fields = tuple(c for c in _SCREEN_FIELDS if c in watch.columns)
    snapshot = {
        "version": VERSION,
        "config_hash": config_hash(),
        "prereg_doc": PREREG_DOC,
        "as_of": str(as_of),
        "generated_at": date.today().isoformat(),
        "universe": {"label": "低位池（三段、非 ST）", "n": int(low_pool.height)},
        "funnel": funnel,
        "screened_count": int(gated.height),
        "strict_count": int(gated.filter(pl.col("strict")).height),
        "screened": _pick(gated, screen_fields),
        "watchlist": _pick(watch, watch_fields),
        "template": _template(df),
        "gates": [dict(g) for g in GATES_META],
        "weights": WEIGHTS,
        "limits": LIMITS,
        "watch_rule": (
            f"闸门内按 composite 降序，取前 {WATCH_N} 个行业互不重复的标的；"
            f"3年低位 = pct3y≤{LIMITS['pct3y_strict']:.0%}（只标注，不参与入选）"
        ),
    }
    return snapshot, df


# ------------------------------------------------------------------ 跟踪与失效


def _check(key: str, label: str, ok: bool | None, detail: str) -> dict:
    return {"key": key, "label": label, "ok": ok, "detail": detail}


def evaluate_entry(
    entry: dict,
    row: dict | None,
    holding_days: int,
    return_since: float | None,
    as_of: str,
) -> dict:
    """对一条观察记录做失效检查（只用于展示与移出清单，不是买卖信号）。

    失效线（`LIMITS` 固定）：
    - 位置：现价跌破建仓时估算的前低 `entry_low`，或状态退回 downtrend；
    - 成长：TTM 营收 <15% 或 TTM 净利 <0；
    - 现金流：OCF/NI <0.7 或 负债率 >65%；
    - 估值：PE_TTM >35（或 ≤0）。
    满 60 个交易日（`REVIEW_HORIZON`）→ `matured`（到期复核，非失效）。
    """
    checks: list[dict] = []
    invalid_reasons: list[str] = []
    if row is None:
        return {
            "status": "tracking",
            "status_reason": "当前截面无该标的数据（停牌/退市/未匹配），保留待复核",
            "holding_days": holding_days,
            "return_since": return_since,
            "last_eval_as_of": as_of,
            "checks": [],
        }
    price = _num(row.get("price"))
    entry_low = _num(entry.get("entry_low"))
    state = row.get("state")
    if entry_low is not None and price is not None:
        broke = price < entry_low
        checks.append(_check(
            "low", "前低", not broke,
            f"现价 {price:.2f} {'<' if broke else '≥'} 建仓前低 {entry_low:.2f}",
        ))
        if broke:
            invalid_reasons.append("跌破建仓前低")
    if entry.get("entry_state") == "bottom_forming":
        back = state == "downtrend"
        checks.append(_check(
            "state", "状态", not back,
            f"{state}" + ("（退回下行）" if back else ""),
        ))
        if back:
            invalid_reasons.append("状态退回下行")

    rev = _num(row.get("rev_yoy"))
    ni = _num(row.get("ni_yoy"))
    if rev is not None and ni is not None:
        growth_ok = rev >= LIMITS["rev_yoy_min"] and ni >= LIMITS["ni_invalidate_min"]
        checks.append(_check("growth", "成长", growth_ok, f"TTM 营收 {rev:.1%} · 净利 {ni:.1%}"))
        if not growth_ok:
            invalid_reasons.append("成长失速")
    ocf = _num(row.get("ocf_ni"))
    debt = _num(row.get("debt"))
    if ocf is not None and debt is not None:
        cash_ok = ocf >= LIMITS["ocf_ni_min"] and debt <= LIMITS["debt_max"]
        checks.append(_check("cash", "现金流", cash_ok, f"OCF/NI {ocf:.2f} · 负债率 {debt:.1%}"))
        if not cash_ok:
            invalid_reasons.append("现金流/杠杆恶化")
    pe = _num(row.get("pe_ttm"))
    if pe is not None:
        value_ok = 0 < pe <= LIMITS["pe_invalidate"]
        checks.append(_check("value", "估值", value_ok, f"PE {pe:.1f}"))
        if not value_ok:
            invalid_reasons.append("估值透支")

    if invalid_reasons:
        status, reason = "invalid", "；".join(dict.fromkeys(invalid_reasons))
    elif holding_days >= REVIEW_HORIZON:
        status, reason = "matured", f"已满 {REVIEW_HORIZON} 个交易日，进入复核"
    else:
        status, reason = "tracking", None
    return {
        "status": status,
        "status_reason": reason,
        "holding_days": int(holding_days),
        "return_since": return_since,
        "last_eval_as_of": as_of,
        "checks": checks,
    }


def load_track(data_dir: Path) -> dict:
    p = data_dir / "low_position" / "growth_track.json"
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(_EMPTY_TRACK)
    if not isinstance(raw, dict) or not isinstance(raw.get("entries"), list):
        return dict(_EMPTY_TRACK)
    return raw


def _trading_days_between(dates: list[date], start: str, end: str) -> int:
    s = date.fromisoformat(start)
    e = date.fromisoformat(end)
    return sum(1 for d in dates if s < d <= e)


def update_track(
    data_dir: Path,
    snapshot: dict,
    df: pl.DataFrame,
    prices: pl.DataFrame,
    track: dict,
) -> dict:
    """把当前观察清单落成记录，并对所有未失效记录重算失效线与持有收益。"""
    as_of = snapshot["as_of"]
    dates: list[date] = []
    try:
        dates = sorted(pl.read_parquet(data_dir / "stock_state_history.parquet", columns=["date"])["date"].to_list())
    except (OSError, pl.exceptions.PolarsError):
        dates = []
    entries: list[dict] = list(track.get("entries") or [])
    by_id = {e.get("id"): i for i, e in enumerate(entries)}

    rows_by_symbol = {str(r["symbol"]): r for r in df.iter_rows(named=True)}

    # 新观察
    for w in snapshot.get("watchlist") or []:
        sym = w["symbol"]
        eid = f"{as_of}:{sym}"
        if eid in by_id:
            continue
        row = rows_by_symbol.get(sym) or {}
        entries.append({
            "id": eid,
            "symbol": sym,
            "name": w.get("name") or row.get("name"),
            "industry": w.get("industry"),
            "config_hash": snapshot.get("config_hash"),
            "added_as_of": as_of,
            "added_rank": w.get("rank"),
            "added_composite": w.get("composite"),
            "entry_state": w.get("state"),
            "entry_stage": w.get("stage"),
            "entry_price": w.get("price"),
            "entry_low": w.get("low_ref"),
            "entry_gap_pp": w.get("gap_pp"),
            "entry_metrics": {
                "rev_yoy": w.get("rev_yoy"), "ni_yoy": w.get("ni_yoy"),
                "q_rev_yoy": w.get("q_rev_yoy"), "q_ni_yoy": w.get("q_ni_yoy"),
                "roe": w.get("roe"), "ocf_ni": w.get("ocf_ni"), "debt": w.get("debt"),
                "pe_ttm": w.get("pe_ttm"), "peg": w.get("peg"), "pb": w.get("pb"),
                "pct3y": w.get("pct3y"), "dd250": w.get("dd250"),
            },
            "status": "tracking",
            "status_reason": None,
            "holding_days": 0,
            "return_since": 0.0,
            "last_eval_as_of": as_of,
            "checks": [],
        })

    # 价格序列：symbol → {date: adj_close}
    pmap: dict[str, dict[date, float]] = {}
    for r in prices.filter(pl.col("symbol").is_in([e["symbol"] for e in entries])).iter_rows(named=True):
        pmap.setdefault(str(r["symbol"]), {})[r["date"]] = float(r["adj_close"])

    for e in entries:
        # 旧记录补齐口径指纹（不覆盖已有值）
        e.setdefault("config_hash", snapshot.get("config_hash"))
        if e.get("status") == "invalid":
            continue
        sym = e["symbol"]
        added = e.get("added_as_of")
        row = rows_by_symbol.get(sym)
        holding = _trading_days_between(dates, added, as_of) if added and dates else 0
        ret = None
        pm = pmap.get(sym, {})
        try:
            p0 = pm.get(date.fromisoformat(str(added)))
            p1 = pm.get(date.fromisoformat(str(as_of)))
            if p0 and p1 and p0 > 0:
                ret = p1 / p0 - 1.0
        except ValueError:
            ret = None
        e.update(evaluate_entry(e, row, holding, ret, as_of))

    return {
        "version": 1,
        "config_hash": snapshot.get("config_hash"),
        "review_horizon": REVIEW_HORIZON,
        "entries": entries,
    }


# ------------------------------------------------------------------ 日更落盘


def read_artifact(data_dir: Path) -> dict | None:
    """读取上一版 growth.json（缺失/不可读/非对象 → None）。"""
    p = data_dir / "low_position" / "growth.json"
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def freeze_prereg(prev: dict | None, snapshot: dict) -> dict:
    """同一版本且同一口径指纹才沿用上一版冻结的 prereg；否则清空等人工回放。

    日常日更只重算「当前截面 + 跟踪」。预注册回放的窗口会随日期滚动，不能每天
    自动重跑 —— 换版本/改口径后由研究流程跑完整脚本回填。
    """
    out = dict(snapshot)
    same = (
        isinstance(prev, dict)
        and prev.get("version") == snapshot.get("version")
        and prev.get("config_hash") == snapshot.get("config_hash")
    )
    out["prereg"] = prev.get("prereg") if same else None
    return out


def persist_snapshot(data_dir: Path, snapshot: dict, df: pl.DataFrame) -> dict:
    """把当前截面与跟踪账本原子落盘；返回带 tracking/caveat 的 snapshot。"""
    track = load_track(data_dir)
    years = [str(snapshot["as_of"])[:4]] + [
        str(e.get("added_as_of"))[:4] for e in track.get("entries") or [] if e.get("added_as_of")
    ]
    prices = load_adj_prices(data_dir, start=f"{min(years)}-01")
    track = update_track(data_dir, snapshot, df, prices, track)
    out = {
        **snapshot,
        "tracking": {
            "entries": track["entries"],
            "review_horizon": track["review_horizon"],
            "config_hash": track.get("config_hash"),
        },
        "caveat": SNAPSHOT_CAVEAT,
    }
    folder = data_dir / "low_position"
    folder.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        folder / "growth.json",
        json.dumps(out, ensure_ascii=False, indent=1, default=str),
    )
    atomic_write_text(
        folder / "growth_track.json",
        json.dumps(track, ensure_ascii=False, indent=1, default=str),
    )
    return out


def refresh_snapshot(data_dir: Path) -> dict:
    """盘后自动日更：重算成长清单截面与跟踪，预注册结论保持冻结。"""
    snapshot, df = build_snapshot(data_dir)
    snapshot = freeze_prereg(read_artifact(data_dir), snapshot)
    return persist_snapshot(data_dir, snapshot, df)


# ------------------------------------------------------------------ 产物读取（服务层）


def empty_growth(reason: str, as_of: str | None = None) -> dict:
    return {
        "available": False,
        "reason": reason,
        "stale": False,
        "as_of": as_of,
        "generated_at": None,
        "version": VERSION,
        "config_hash": config_hash(),
        "prereg_doc": PREREG_DOC,
        "universe": None,
        "funnel": [],
        "screened_count": 0,
        "strict_count": 0,
        "screened": [],
        "watchlist": [],
        "template": None,
        "gates": [],
        "weights": WEIGHTS,
        "limits": LIMITS,
        "watch_rule": "",
        "prereg": None,
        "tracking": {"entries": [], "review_horizon": REVIEW_HORIZON},
        "caveat": "成长低位清单尚未生成；先运行 backend/scripts/low_position_growth.py（或 python -m scripts.low_position_growth）。缺失不补零。",
    }


def load_growth(data_dir: Path, page_as_of: str | None = None) -> dict:
    """读取 `growth.json` + `growth_track.json`，并与页面五态日对比是否过期。"""
    p = data_dir / "low_position" / "growth.json"
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_growth("data/low_position/growth.json 缺失或不可读", page_as_of)
    if not isinstance(payload, dict) or payload.get("version") != VERSION:
        return empty_growth("growth.json 版本不匹配或不可读", page_as_of)
    out = dict(payload)
    out["available"] = True
    out["reason"] = None
    track = load_track(data_dir)
    out["tracking"] = {
        "entries": track.get("entries") or [],
        "review_horizon": track.get("review_horizon", REVIEW_HORIZON),
        "config_hash": track.get("config_hash"),
    }
    out["stale"] = bool(page_as_of and payload.get("as_of") != page_as_of)
    return out
