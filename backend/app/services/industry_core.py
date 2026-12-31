"""行业核心 · 价格纪律（`/industry-core` 研究口径，v1.3）。

回答三件事：
1. 每个同花顺行业（分类首段）里，按可复核口径谁是「绝对核心」；
2. 这只核心现在的价格，落在自身历史 PE/FCF 估值带的哪一档（合理 / 便宜 / 极端）；
3. 若要在恐慌下跌里买，缺哪几个条件；哪些条件已经满足。

这不是买入判定，也没有通过预注册或前向验证。页面只把它当作观察与执行纪律的
研究工具：一个单一「建议买入价」会隐藏估值锚与前提，这里改用三档价格带 +
条件清单 + 陷阱雷达 + 预期差。v1.2 起 PB 不再作为价格参考；金融业缺少行业专用
模型时不提供价格带。口径见 `docs/industry-core-prereg-20261230.md`。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import polars as pl

from app.services import low_position_growth as g
from app.services import low_position_normalized as gn
from app.services import low_position_value as lpv
from app.services import market_context
from app.services.fs_utils import atomic_write_text

VERSION = "industry-core-v1.3-20261230"
PREREG_DOC = "docs/industry-core-prereg-20261230.md"

#: 核心资格：至少 5 个年报、行业市值前 3、行业营收前 5、10 年均值为正。
MIN_CORE_YEARS = 5
CORE_MCAP_RANK_MAX = 3
CORE_REV_RANK_MAX = 5
CORE_WEIGHTS: dict[str, float] = {
    "mcap": 0.30, "revenue": 0.20, "roe": 0.15, "ocf": 0.10, "ni_stability": 0.25,
}
#: 价格带：近 10 年自身估值分布，月度采样；至少 12 个有效样本。
HISTORY_YEARS = 10
HISTORY_MIN_YEARS = 5
HISTORY_MIN_SAMPLES = 12
#: 分位：合理带 40–60；便宜带 10–30；极端带 ≤5。FCF 收益率反向（越高越便宜）。
BAND_PERCENTILES: dict[str, tuple[float, ...]] = {
    "fair": (0.40, 0.60),
    "cheap": (0.10, 0.30),
    "extreme": (0.05,),
}
YIELD_PERCENTILES: dict[str, tuple[float, ...]] = {
    "fair": (0.40, 0.60),
    "cheap": (0.70, 0.90),
    "extreme": (0.95,),
}
FINANCIAL_INDUSTRIES = frozenset({"银行", "保险", "证券", "多元金融"})
#: 条件阈值（研究口径；与页面说明、预注册文档保持同源）。
STRESS_RET20_PCT = 0.20
MIN_NORM_ROE = 0.10
MIN_OCF_NI = 0.70
MAX_DEBT = 0.65
MAX_CYCLE_POS = 1.5
MIN_POS_YEAR_RATIO = 0.70
#: 陷阱雷达（研究提示，阈值未经过前向验证；不改变 7 项条件）。
TRAP_HOLDER_YOY_WARN = 0.30
TRAP_UNLOCK_180D_WARN = 0.05
TRAP_DILUTION_YOY_WARN = 0.05
TRAP_CAPEX_OCF_WARN = 1.0
TRAP_ACCRUAL_ASSETS_WARN = 0.08
TRAP_GAPS = [
    "审计意见", "监管问询/处罚", "股权质押", "大股东增减持", "分析师预期修正",
]
TRAP_NOTE = (
    "陷阱雷达只使用本地可复核数据，阈值是研究提示而非已证实的否决规则；"
    "审计意见、监管问询/处罚、股权质押、大股东增减持、分析师预期修正尚未接入，"
    "因此「没有提示」不能推断为不是陷阱。"
)
EXPECT_REQUIRED_RETURNS: tuple[float, ...] = (0.08, 0.10, 0.12)
EXPECT_NOTE = (
    "以近 10 年正常化 FCF（OCF − Capex）为基数，永续零增长价值 = FCF / 要求回报，"
    "隐含永续增速 = 要求回报 − 正常化 FCF 收益率；要求回报是 8%/10%/12% 情景假设，"
    "未扣净现金/有息负债，也不是完整 DCF。隐含 FCF 增速与历史营收 CAGR 不是同一口径，"
    "只作参照；只作预期诊断，不参与 7 项条件。"
)

_CAVEAT = (
    "价格带来自自身历史 PE/FCF 估值分布，是研究口径而不是目标价或收益预测；"
    "本版不使用市净率作为价格参考，金融业缺少行业专用模型时不提供价格带。"
    "「条件满足」也不等于建议买入；尚未完成预注册的样本外检验，"
    "规则与阈值会先进入前向验证，未经确认不接入任何策略/监控。"
)

_EMPTY_METHOD = {
    "key": "none", "label": "—", "current": None, "percentile": None,
    "bands": None, "samples": 0, "history_years": 0, "zone": "unavailable",
}
_ZONE_CN = {
    "extreme": "极端带", "cheap": "便宜带", "fair": "合理带",
    "expensive": "偏贵", "unavailable": "无法锚定",
}


def config_hash() -> str:
    payload = json.dumps(
        {
            "version": VERSION,
            "core": {
                "min_years": MIN_CORE_YEARS, "mcap_rank": CORE_MCAP_RANK_MAX,
                "rev_rank": CORE_REV_RANK_MAX, "weights": CORE_WEIGHTS,
            },
            "bands": {
                "history_years": HISTORY_YEARS, "min_years": HISTORY_MIN_YEARS,
                "min_samples": HISTORY_MIN_SAMPLES, "percentiles": BAND_PERCENTILES,
                "yield_percentiles": YIELD_PERCENTILES,
                "financial": sorted(FINANCIAL_INDUSTRIES),
                "methods": ["norm_pe", "ttm_pe", "norm_fcf_yield"],
                "financial_anchor": "unavailable",
            },
            "conditions": {
                "stress_ret20_pct": STRESS_RET20_PCT, "min_norm_roe": MIN_NORM_ROE,
                "min_ocf_ni": MIN_OCF_NI, "max_debt": MAX_DEBT,
                "max_cycle_pos": MAX_CYCLE_POS, "min_pos_year_ratio": MIN_POS_YEAR_RATIO,
            },
            "traps": {
                "holder_yoy_warn": TRAP_HOLDER_YOY_WARN,
                "unlock_180d_warn": TRAP_UNLOCK_180D_WARN,
                "dilution_yoy_warn": TRAP_DILUTION_YOY_WARN,
                "capex_ocf_warn": TRAP_CAPEX_OCF_WARN,
                "accrual_assets_warn": TRAP_ACCRUAL_ASSETS_WARN,
            },
            "expectations": {
                "required_returns": list(EXPECT_REQUIRED_RETURNS),
                "base": "10y_normalized_fcf",
                "net_debt_adjusted": False,
            },
        },
        sort_keys=True, ensure_ascii=False,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and math.isfinite(float(v))


def _round(v: Any, digits: int = 4) -> Any:
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        if not math.isfinite(float(v)):
            return None
        return round(float(v), digits)
    return v


def _bool(v: Any) -> bool:
    return bool(v) if v is not None else False


def _pct_text(v: Any, *, signed: bool = True, digits: int = 1) -> str:
    if not _finite(v):
        return "—"
    sign = "+" if signed and float(v) > 0 else ""
    return f"{sign}{float(v) * 100:.{digits}f}%"


def _pp_text(v: Any, digits: int = 1) -> str:
    if not _finite(v):
        return "—"
    sign = "+" if float(v) > 0 else ""
    return f"{sign}{float(v) * 100:.{digits}f}pp"


def _num_text(v: Any, digits: int = 2, suffix: str = "") -> str:
    if not _finite(v):
        return "—"
    return f"{float(v):.{digits}f}{suffix}"


def _money_text(v: Any) -> str:
    if not _finite(v):
        return "—"
    return f"{float(v) / 1e8:.1f}亿"


def _zone_text(zone: str) -> str:
    return _ZONE_CN.get(zone, zone)


def _progress_as_of(data_dir: Path) -> str | None:
    try:
        df = pl.read_parquet(data_dir / "stock_state_progress.parquet", columns=["as_of"])
    except (OSError, KeyError, pl.exceptions.PolarsError):
        return None
    return str(df["as_of"][0]) if df.height else None


def progress_as_of(data_dir: Path) -> str | None:
    """当前页面五态日；API 用于给产物标记 stale。"""
    return _progress_as_of(data_dir)


def _current_rs(rs: pl.DataFrame, as_of: date) -> pl.DataFrame:
    return (
        rs.filter(pl.col("known_date") <= as_of)
        .sort(["symbol", "known_date"])
        .group_by("symbol").last()
        .select([
            "symbol", "n_years", "pos_year_ratio", "norm_mean_ni", "norm_mean_eq",
            "norm_mean_ocf", "norm_mean_capex", "norm_roe", "norm_ocf_ni",
            "norm_rev_cagr",
        ])
    )


def _latest_annual_year(annuals: pl.DataFrame, as_of: date) -> int | None:
    if annuals.is_empty():
        return None
    known = annuals.filter(pl.date(pl.col("year") + 1, 4, 30) <= as_of)["year"]
    return int(known.max()) if known.len() else None


def _stability(annuals: pl.DataFrame, base: pl.DataFrame, latest_year: int) -> pl.DataFrame:
    """近 5 个年报里，营收/净利在该行业排前三的次数（核心地位的稳定性）。"""
    ind = base.select(["symbol", "industry"]).drop_nulls().unique("symbol")
    a = (
        annuals.join(ind, on="symbol", how="inner")
        .filter((pl.col("year") >= latest_year - 4) & (pl.col("year") <= latest_year))
        .with_columns([
            pl.col("rev").rank("ordinal", descending=True)
            .over(["industry", "year"]).alias("_rev_rank_y"),
            pl.col("ni").rank("ordinal", descending=True)
            .over(["industry", "year"]).alias("_ni_rank_y"),
        ])
    )
    return (
        a.group_by("symbol").agg([
            (pl.col("_rev_rank_y") <= 3).sum().alias("rev_top3_years"),
            (pl.col("_ni_rank_y") <= 3).sum().alias("ni_top3_years"),
            pl.len().alias("stable_years"),
        ])
    )


def _select_cores(data_dir: Path, as_of: date) -> tuple[pl.DataFrame, dict[str, Any]]:
    panel, _ = lpv.snapshot_panel(data_dir, with_dd250=False)
    if panel.is_empty():
        raise ValueError("没有个股五态进度，无法识别行业核心")
    panel = panel.with_columns(pl.col("current_name").alias("_name"))
    annuals = gn.load_annuals(data_dir)
    if annuals.is_empty():
        raise ValueError("没有年度财务数据，无法识别行业核心")
    latest_year = _latest_annual_year(annuals, as_of)
    if latest_year is None:
        raise ValueError("没有截至五态日的年报，无法识别行业核心")
    rs = gn.rolling_stats(annuals)
    rs_cur = _current_rs(rs, as_of)
    rev = (
        annuals.filter(pl.col("year") == latest_year)
        .select(["symbol", "rev"])
        .rename({"rev": "last_rev"})
    )
    base = panel.filter(
        (~pl.col("is_st").fill_null(False)) & (pl.col("mcap") > 0)
        & pl.col("industry").is_not_null()
    )
    base = (
        base.join(rs_cur, on="symbol", how="left")
        .join(rev, on="symbol", how="left")
        .join(_stability(annuals, base, latest_year), on="symbol", how="left")
    )
    base = base.with_columns([
        pl.col("last_rev").rank("ordinal", descending=True).over("industry").alias("rev_rank"),
        pl.col("mcap").rank("ordinal", descending=True).over("industry").alias("mcap_rank"),
        pl.col("rev_top3_years").fill_null(0),
        pl.col("ni_top3_years").fill_null(0),
        pl.col("stable_years").fill_null(0),
    ])
    industries = sorted(base["industry"].drop_nulls().unique().to_list())
    elig = base.filter(
        (pl.col("n_years") >= MIN_CORE_YEARS)
        & (pl.col("norm_mean_eq") > 0)
        & (pl.col("last_rev") > 0)
        & (pl.col("mcap_rank") <= CORE_MCAP_RANK_MAX)
        & (pl.col("rev_rank") <= CORE_REV_RANK_MAX)
    )
    if elig.is_empty():
        return elig, {"industries": industries, "missing": industries, "latest_year": latest_year}
    elig = elig.with_columns(pl.len().over("industry").alias("_elig_n"))
    n = pl.col("_elig_n").cast(pl.Float64)
    denom = (n - 1.0).clip(lower_bound=1.0)

    def _pct(col: str) -> pl.Expr:
        rank = pl.col(col).rank("ordinal", descending=True).over("industry")
        return (
            pl.when(pl.col("_elig_n") <= 1).then(1.0)
            .when(pl.col(col).is_null()).then(0.0)
            .otherwise(1.0 - (rank - 1.0) / denom)
        )

    elig = elig.with_columns([
        _pct("mcap").alias("p_mcap"),
        _pct("last_rev").alias("p_revenue"),
        _pct("norm_roe").alias("p_roe"),
        _pct("norm_ocf_ni").alias("p_ocf"),
        (pl.col("ni_top3_years") / 5.0).alias("p_ni_stability"),
    ]).with_columns([
        (
            CORE_WEIGHTS["mcap"] * pl.col("p_mcap")
            + CORE_WEIGHTS["revenue"] * pl.col("p_revenue")
            + CORE_WEIGHTS["roe"] * pl.col("p_roe")
            + CORE_WEIGHTS["ocf"] * pl.col("p_ocf")
            + CORE_WEIGHTS["ni_stability"] * pl.col("p_ni_stability")
        ).alias("core_score"),
    ])
    cores = (
        elig.sort(["industry", "core_score", "mcap"], descending=[False, True, True])
        .unique(subset=["industry"], keep="first")
        .sort(["core_score", "mcap"], descending=[True, True])
        .with_columns(
            ((pl.col("mcap_rank") <= 2) & (pl.col("ni_top3_years") >= 3)).alias("core_stable")
        )
    )
    missing = sorted(set(industries) - set(cores["industry"].to_list()))
    return cores, {
        "industries": industries, "missing": missing, "latest_year": latest_year,
        "eligible": elig.height,
    }


def _price_history(data_dir: Path, symbols: list[str], as_of: date) -> pl.DataFrame:
    kdir = data_dir / "kline_daily_enriched"
    start = f"{as_of.year - HISTORY_YEARS}-{as_of.month:02d}"
    end = as_of.isoformat()
    try:
        labels = sorted(
            e.name[5:] for e in os.scandir(kdir)
            if e.name.startswith("date=") and start <= e.name[5:] <= end
        )
    except OSError:
        return pl.DataFrame()
    files = [str(kdir / f"date={x}" / "part.parquet") for x in labels
             if (kdir / f"date={x}" / "part.parquet").is_file()]
    if not files:
        return pl.DataFrame()
    want = pl.col("symbol").is_in(symbols)
    px = (
        pl.scan_parquet(files, extra_columns="ignore")
        .filter(want)
        .select(["symbol", "date", "close", "raw_close"])
        .collect()
        .with_columns([
            pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            pl.col("date").cast(pl.Date),
        ])
    )
    if px.is_empty():
        return px
    return (
        px.filter((pl.col("date") <= as_of) & (pl.col("close") > 0))
        .rename({"close": "adj_close"})
        .select(["symbol", "date", "raw_close", "adj_close"])
    )


def _price_metrics(prices: pl.DataFrame) -> dict[str, dict[str, Any]]:
    if prices.is_empty():
        return {}
    p = prices.sort(["symbol", "date"]).with_columns([
        (pl.col("adj_close") / pl.col("adj_close").shift(5).over("symbol") - 1.0).alias("_r5"),
        (pl.col("adj_close") / pl.col("adj_close").shift(20).over("symbol") - 1.0).alias("_r20"),
        pl.col("adj_close").rolling_max(250, min_samples=60).over("symbol").alias("_hi250"),
    ])
    cur = (
        p.sort("date").group_by("symbol").last()
        .select([
            "symbol", "date",
            pl.col("_r5").alias("ret5"), pl.col("_r20").alias("ret20"),
            (pl.col("adj_close") / pl.col("_hi250") - 1.0).alias("dd250"),
        ])
    )
    hist = p.filter(pl.col("_r20").is_not_null()).select(["symbol", pl.col("_r20")])
    pct = (
        hist.join(cur.select(["symbol", pl.col("ret20").alias("_cur")]), on="symbol")
        .group_by("symbol").agg(
            (pl.col("_r20") <= pl.col("_cur")).mean().alias("ret20_pct")
        )
    )
    out: dict[str, dict[str, Any]] = {}
    cur = cur.join(pct, on="symbol", how="left")
    for r in cur.iter_rows(named=True):
        out[str(r["symbol"])] = {
            "price_date": str(r["date"]), "ret5": _round(r["ret5"]),
            "ret20": _round(r["ret20"]), "ret20_pct": _round(r["ret20_pct"]),
            "dd250": _round(r["dd250"]),
        }
    return out


def _shares_history(data_dir: Path, symbols: list[str]) -> pl.DataFrame:
    try:
        s = pl.read_parquet(
            data_dir / "financials" / "shares" / "part.parquet",
            columns=["symbol", "period_end", "announce_date", "total_shares"],
        )
    except (OSError, pl.exceptions.PolarsError):
        return pl.DataFrame()
    s = s.filter(pl.col("symbol").is_in(symbols)).with_columns([
        pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
        pl.col("period_end").cast(pl.Date),
        pl.coalesce([pl.col("announce_date").cast(pl.Date), pl.col("period_end").cast(pl.Date)])
        .alias("known_date"),
    ]).filter(pl.col("total_shares") > 0)
    return (
        s.sort(["symbol", "known_date"]).unique(subset=["symbol", "known_date"], keep="last")
        .select(["symbol", "known_date", "total_shares"])
    )


def _valuation_samples(
    prices: pl.DataFrame, shares: pl.DataFrame, rs: pl.DataFrame,
    fund: pl.DataFrame,
) -> pl.DataFrame:
    if prices.is_empty() or shares.is_empty() or rs.is_empty():
        return pl.DataFrame()
    samples = (
        prices.with_columns(pl.col("date").dt.strftime("%Y-%m").alias("_month"))
        .sort(["symbol", "date"]).group_by(["symbol", "_month"]).last()
        .select(["symbol", "date", pl.col("raw_close").alias("close")])
    )
    samples = samples.sort(["symbol", "date"]).join_asof(
        shares.sort(["symbol", "known_date"]),
        left_on="date", right_on="known_date", by="symbol", strategy="backward",
    ).drop("known_date").join_asof(
        rs.sort(["symbol", "known_date"]).select([
            "symbol", "known_date", "n_years", "norm_mean_ni", "norm_mean_eq",
            "norm_mean_ocf", "norm_mean_capex",
        ]),
        left_on="date", right_on="known_date", by="symbol", strategy="backward",
    ).drop("known_date").join_asof(
        fund.sort(["symbol", "known_date"]).select(["symbol", "known_date", "ttm_ni"]),
        left_on="date", right_on="known_date", by="symbol", strategy="backward",
    ).drop("known_date")
    samples = samples.with_columns(
        (pl.col("close") * pl.col("total_shares")).alias("mcap")
    ).filter(
        pl.col("mcap").is_not_null() & (pl.col("mcap") > 0)
        & pl.col("n_years").is_not_null()
    ).with_columns([
        pl.when(pl.col("norm_mean_ni") > 0)
        .then(pl.col("mcap") / pl.col("norm_mean_ni")).otherwise(None).alias("norm_pe"),
        pl.when(pl.col("norm_mean_ocf").is_not_null())
        .then(
            (pl.col("norm_mean_ocf") - pl.coalesce([pl.col("norm_mean_capex"), pl.lit(0.0)]))
            / pl.col("mcap")
        ).otherwise(None).alias("norm_fcf_yield"),
        pl.when(pl.col("ttm_ni") > 0)
        .then(pl.col("mcap") / pl.col("ttm_ni")).otherwise(None).alias("ttm_pe"),
    ])
    return samples.filter(pl.col("n_years") >= HISTORY_MIN_YEARS)


def _q(series: pl.Series, p: float) -> float | None:
    s = series.drop_nulls()
    if not s.len():
        return None
    v = s.quantile(p)
    return float(v) if v is not None else None


def _zone_from_pct(pct: float | None, cheap_side: str) -> str:
    if pct is None:
        return "unavailable"
    if cheap_side == "high":
        if pct >= 0.95:
            return "extreme"
        if pct >= 0.70:
            return "cheap"
        if pct >= 0.40:
            return "fair"
        return "expensive"
    if pct <= 0.05:
        return "extreme"
    if pct <= 0.30:
        return "cheap"
    if pct <= 0.60:
        return "fair"
    return "expensive"


def _method_bands(
    key: str, hist: pl.DataFrame, current_price: float | None, per_share: float | None,
    current_value: float | None,
) -> dict[str, Any] | None:
    if current_price is None or per_share is None or per_share <= 0:
        return None
    vals = hist[key].drop_nulls()
    if not vals.len() or vals.len() < HISTORY_MIN_SAMPLES:
        return None
    if key == "norm_fcf_yield":
        vals = vals.filter(vals > 0)
        if not vals.len() or vals.len() < HISTORY_MIN_SAMPLES:
            return None
        # cheap = high yield -> low price
        fair_lo, fair_hi = _q(vals, 0.60), _q(vals, 0.40)
        cheap_lo, cheap_hi = _q(vals, 0.90), _q(vals, 0.70)
        ext = _q(vals, 0.95)
        if None in (fair_lo, fair_hi, cheap_lo, cheap_hi, ext):
            return None
        bands = {
            "fair": sorted([per_share / fair_lo, per_share / fair_hi]),
            "cheap": sorted([per_share / cheap_lo, per_share / cheap_hi]),
            "extreme": per_share / ext,
        }
        pct = float((vals <= current_value).mean()) if current_value is not None else None
        cheap_side = "high"
    else:
        fair_lo, fair_hi = _q(vals, 0.40), _q(vals, 0.60)
        cheap_lo, cheap_hi = _q(vals, 0.10), _q(vals, 0.30)
        ext = _q(vals, 0.05)
        if None in (fair_lo, fair_hi, cheap_lo, cheap_hi, ext):
            return None
        bands = {
            "fair": sorted([per_share * fair_lo, per_share * fair_hi]),
            "cheap": sorted([per_share * cheap_lo, per_share * cheap_hi]),
            "extreme": per_share * ext,
        }
        pct = float((vals <= current_value).mean()) if current_value is not None else None
        cheap_side = "low"
    return {
        "key": key, "current": current_value, "percentile": pct,
        "bands": {k: _round(v, 2) if isinstance(v, float) else [round(x, 2) for x in v]
                  for k, v in bands.items()},
        "samples": int(vals.len()), "history_years": int(hist["_year"].n_unique()),
        "zone": _zone_from_pct(pct, cheap_side), "cheap_side": cheap_side,
    }


def _bands(
    row: dict[str, Any], hist: pl.DataFrame,
) -> tuple[dict[str, Any] | None, dict[str, Any], list[str]]:
    price = row.get("raw_close")
    shares = row.get("total_shares")
    if not _finite(price) or not _finite(shares) or shares <= 0:
        reason = "缺少现价或股本"
        return None, {"methods": {}, "warnings": [reason], "reason": reason}, [reason]
    is_fin = str(row.get("industry") or "") in FINANCIAL_INDUSTRIES
    if is_fin:
        reason = (
            "金融业缺少行业专用模型（资产质量/PPOP/EV 等）；"
            "本版不提供 PB 或通用 PE/FCF 价格带"
        )
        return None, {"methods": {}, "warnings": [reason], "reason": reason}, [reason]
    price = float(price)
    shares = float(shares)
    ni = row.get("norm_mean_ni")
    ocf, capex = row.get("norm_mean_ocf"), row.get("norm_mean_capex")
    mcap = row.get("mcap")
    cur = {}
    if _finite(ni) and ni > 0 and _finite(mcap):
        cur["norm_pe"] = float(mcap) / float(ni)
    if _finite(ocf) and _finite(mcap) and mcap > 0:
        cur["norm_fcf_yield"] = (float(ocf) - (float(capex) if _finite(capex) else 0.0)) / float(mcap)
    ttm_ni = row.get("ttm_ni")
    if _finite(ttm_ni) and ttm_ni > 0 and _finite(mcap):
        cur["ttm_pe"] = float(mcap) / float(ttm_ni)
    per_share = {
        "norm_pe": (float(ni) / shares) if _finite(ni) and ni > 0 else None,
        "norm_fcf_yield": (
            (float(ocf) - (float(capex) if _finite(capex) else 0.0)) / shares
            if _finite(ocf) else None
        ),
        "ttm_pe": (float(ttm_ni) / shares) if _finite(ttm_ni) and ttm_ni > 0 else None,
    }
    cycle_pos = row.get("cycle_pos")
    rev_cagr = row.get("norm_rev_cagr")
    growth = (
        _finite(cycle_pos) and float(cycle_pos) > MAX_CYCLE_POS
        and _finite(rev_cagr) and float(rev_cagr) >= 0.10
    )
    if growth:
        order = ["ttm_pe", "norm_pe", "norm_fcf_yield"]
    else:
        order = ["norm_pe", "ttm_pe", "norm_fcf_yield"]
    methods: dict[str, Any] = {}
    for key in order:
        m = _method_bands(key, hist, price, per_share.get(key), cur.get(key))
        if m is not None:
            methods[key] = m
    primary = next((methods[k] for k in order if k in methods), None)
    warnings: list[str] = []
    if primary is None:
        reason = "无可用 PE/FCF 估值锚（历史样本不足、持续亏损或缺少现价/股本）"
        return None, {"methods": {}, "warnings": [reason], "reason": reason}, [reason]
    for k, m in methods.items():
        if k != primary["key"] and m["zone"] not in ("unavailable", primary["zone"]):
            warnings.append(f"估值口径分歧：{k} 落在 {m['zone']}，主锚在 {primary['zone']}")
    if primary["key"] == "ttm_pe" and growth:
        warnings.append("当前盈利高于 10 年均值且长周期营收 CAGR ≥10%，主锚改用 TTM PE")
    if _finite(cycle_pos) and float(cycle_pos) > MAX_CYCLE_POS:
        warnings.append("TTM 盈利高于 10 年均值，正常化已平滑周期，仍警惕周期顶")
    if _finite(row.get("n_years")) and int(row["n_years"]) < 10:
        warnings.append(f"正常化窗口只有 {int(row['n_years'])} 年（<10 年）")
    bands = {
        "primary": primary["key"], "zone": primary["zone"],
        "fair": primary["bands"]["fair"], "cheap": primary["bands"]["cheap"],
        "extreme": primary["bands"]["extreme"], "current_percentile": primary["percentile"],
        "history": {
            "samples": primary["samples"], "years": primary["history_years"],
            "window_years": HISTORY_YEARS, "min_years": HISTORY_MIN_YEARS,
        },
        "methods": methods, "warnings": warnings,
        "distance_to_cheap_pct": (
            round(price / primary["bands"]["cheap"][1] - 1.0, 4)
            if primary["bands"]["cheap"][1] > 0 else None
        ),
        "method": (
            "主锚 = 自身近 10 年 PE/FCF 估值分位（月度采样）；"
            "合理带 40–60 / 便宜带 10–30 / 极端带 ≤5。"
            + ("FCF 收益率反向：越高越便宜。" if primary["key"] == "norm_fcf_yield" else "")
        ),
    }
    return bands, {"methods": methods, "warnings": warnings}, warnings


def _market(data_dir: Path, as_of: date) -> dict[str, Any]:
    m = market_context.build_market_context(data_dir, as_of=as_of)
    out: dict[str, Any] = {
        "state": m.get("state"), "breadth_20d": m.get("breadth_20d"),
        "eq_ma20_bp": m.get("eq_ma20_bp"), "note": m.get("note"),
    }
    try:
        idx = pl.read_parquet(data_dir / "index_history" / "000001.SH.parquet")
        idx = idx.filter(pl.col("date").cast(pl.Date) <= as_of).sort("date")
        if idx.height >= 21:
            last = float(idx["close"][-1])
            out["index"] = {
                "symbol": "000001.SH", "as_of": str(idx["date"][-1]),
                "ret20": _round(last / float(idx["close"][-21]) - 1.0),
                "dd250": _round(
                    last / float(idx["close"].tail(250).max()) - 1.0
                ),
            }
    except (OSError, pl.exceptions.PolarsError, ValueError):
        out["index"] = None
    return out


def _merge_current_fields(
    cores: pl.DataFrame, as_of: date, gi: dict[str, pl.DataFrame],
) -> pl.DataFrame:
    fund = (
        gi["fund"].filter(pl.col("known_date") <= as_of)
        .sort(["symbol", "known_date"]).group_by("symbol").last()
        .select(["symbol", pl.col("ni_yoy").alias("ni_yoy"), pl.col("gm_delta").alias("gm_delta"),
                 pl.col("rev_yoy").alias("rev_yoy_fund"),
                 pl.col("ttm_ni").alias("_fund_ni"),
                 pl.col("ttm_ocf").alias("_fund_ocf"),
                 pl.col("ttm_capex").alias("_fund_capex"),
                 pl.col("total_assets").alias("_fund_assets")])
    )
    q = (
        gi["quarterly"].filter(pl.col("known_date") <= as_of)
        .sort(["symbol", "known_date"]).group_by("symbol").last()
        .select([
            "symbol", "q_rev_yoy", "q_ni_yoy", "q_gm_yoy", "gm_streak",
            "ni_accel", "rev_accel",
        ])
    )
    return cores.join(fund, on="symbol", how="left").join(q, on="symbol", how="left")


def _holder_yoy_map(data_dir: Path, as_of: date) -> dict[str, float]:
    try:
        holder = gn.holder_table(data_dir)
    except (OSError, KeyError, pl.exceptions.PolarsError):
        return {}
    if holder.is_empty():
        return {}
    latest = (
        holder.filter(pl.col("known_date") <= as_of)
        .sort(["symbol", "known_date"]).group_by("symbol").last()
    )
    return {
        str(r["symbol"]): float(r["holder_yoy"])
        for r in latest.iter_rows(named=True)
        if _finite(r.get("holder_yoy"))
    }


def _upcoming_unlock_map(data_dir: Path, as_of: date) -> dict[str, float]:
    try:
        lift = pl.read_parquet(
            data_dir / "shareholder" / "lift" / "part.parquet",
            columns=["code", "free_date", "free_ratio"],
        )
        lift = lift.with_columns([
            pl.col("code").cast(pl.Utf8).str.to_uppercase(),
            pl.col("free_date").cast(pl.Utf8).str.to_date(strict=False),
        ]).filter(
            pl.col("free_date").is_not_null()
            & (pl.col("free_date") > as_of)
            & (pl.col("free_date") <= as_of + timedelta(days=180))
            & (pl.col("free_ratio") > 0)
        )
    except (OSError, KeyError, pl.exceptions.PolarsError):
        return {}
    grouped = lift.group_by("code").agg(pl.col("free_ratio").sum().alias("ratio"))
    return {str(r["code"]): float(r["ratio"]) for r in grouped.iter_rows(named=True)}


def _share_dilution_map(shares: pl.DataFrame, as_of: date) -> dict[str, float]:
    if shares.is_empty():
        return {}
    latest = (
        shares.filter(pl.col("known_date") <= as_of)
        .sort(["symbol", "known_date"]).group_by("symbol").last()
        .select(["symbol", pl.col("total_shares").alias("now")])
    )
    old = (
        shares.filter(pl.col("known_date") <= as_of - timedelta(days=365))
        .sort(["symbol", "known_date"]).group_by("symbol").last()
        .select(["symbol", pl.col("total_shares").alias("old")])
    )
    out: dict[str, float] = {}
    for r in latest.join(old, on="symbol", how="inner").iter_rows(named=True):
        if _finite(r.get("now")) and _finite(r.get("old")) and r["old"] > 0:
            out[str(r["symbol"])] = float(r["now"]) / float(r["old"]) - 1.0
    return out


def _trap_flags(
    row: dict[str, Any], is_fin: bool, holder_yoy: float | None,
    unlock_ratio: float | None, dilution: float | None,
) -> list[dict[str, Any]]:
    """陷阱雷达：只报告本地可复核的辅助警告，不参与 7 项条件。"""
    flags: list[dict[str, Any]] = []

    def add(key: str, label: str, detail: str) -> None:
        flags.append({"key": key, "label": label, "severity": "warn", "detail": detail})

    if _finite(holder_yoy) and float(holder_yoy) > TRAP_HOLDER_YOY_WARN:
        add("holder_yoy", f"股东户数同比 {_pct_text(holder_yoy)}",
            "户数上升，筹码可能更分散；这是辅助警告，不是卖出信号。")
    if _finite(unlock_ratio) and float(unlock_ratio) > TRAP_UNLOCK_180D_WARN:
        add("unlock", f"未来 180 天解禁占流通股 {_pct_text(unlock_ratio, signed=False)}",
            "限售股解禁可能形成供给压力；需要结合股东减持公告人工核验。")
    if _finite(dilution) and float(dilution) > TRAP_DILUTION_YOY_WARN:
        add("dilution", f"总股本同比 {_pct_text(dilution)}",
            "股本扩张可能摊薄每股收益；需核验是并购、股权激励还是融资。")
    if not is_fin:
        ocf = row.get("_fund_ocf")
        capex = row.get("_fund_capex")
        ni = row.get("_fund_ni")
        assets = row.get("_fund_assets")
        if _finite(ocf) and float(ocf) > 0 and _finite(capex) \
                and float(capex) / float(ocf) > TRAP_CAPEX_OCF_WARN:
            add("capex", "资本开支高于经营现金流",
                f"TTM 资本开支 {_money_text(capex)} / 经营现金流 {_money_text(ocf)}。")
        if _finite(ni) and float(ni) > 0 and _finite(ocf) and _finite(assets) \
                and float(assets) > 0:
            accrual = (float(ni) - float(ocf)) / float(assets)
            if accrual > TRAP_ACCRUAL_ASSETS_WARN:
                add("accrual", f"应计利润占资产 {_pct_text(accrual, signed=False)}",
                    "净利高于经营现金流且差额相对资产偏高；需检查应收、存货与收入确认。")
    return flags


def _expectations(row: dict[str, Any], is_fin: bool) -> dict[str, Any] | None:
    """简化预期诊断：永续零增长 EPV 与隐含永续 FCF 增速（不是完整 DCF）。"""
    if is_fin:
        return None
    mcap, ocf, capex = row.get("mcap"), row.get("norm_mean_ocf"), row.get("norm_mean_capex")
    if not _finite(mcap) or float(mcap) <= 0 or not _finite(ocf):
        return None
    fcf = float(ocf) - (float(capex) if _finite(capex) else 0.0)
    if fcf <= 0:
        return None
    fcf_yield = fcf / float(mcap)
    scenarios = [
        {
            "required_return": r,
            "epv_ratio": _round(fcf_yield / r),
            "implied_growth": _round(r - fcf_yield),
        }
        for r in EXPECT_REQUIRED_RETURNS
    ]
    return {
        "fcf_yield": _round(fcf_yield),
        "historical_revenue_cagr": _round(row.get("norm_rev_cagr")),
        "scenarios": scenarios,
    }


def _conditions(row: dict[str, Any], bands: dict[str, Any] | None, stress: dict[str, Any],
                is_fin: bool) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    zone = (bands or {}).get("zone", "unavailable")
    checks: list[dict[str, Any]] = []

    def add(key: str, label: str, ok: bool, detail: str) -> None:
        checks.append({"key": key, "label": label, "ok": bool(ok), "detail": detail})

    stable = _bool(row.get("core_stable"))
    add(
        "core", "核心地位稳定", stable,
        f"市值 #{row.get('mcap_rank')} / 营收 #{row.get('rev_rank')}；"
        f"近 5 年营收前三 {int(row.get('rev_top3_years') or 0)}/5、"
        f"净利前三 {int(row.get('ni_top3_years') or 0)}/5；{int(row.get('n_years') or 0)} 年账",
    )
    add(
        "valuation", "价格进入便宜/极端带", zone in ("cheap", "extreme"),
        f"现价 {_round(row.get('raw_close'), 2)}；{_zone_text(zone)}；"
        f"距便宜带上沿 {_pct_text((bands or {}).get('distance_to_cheap_pct'))}",
    )
    rev_yoy, ni_yoy = row.get("rev_yoy"), row.get("ni_yoy")
    q_rev, q_ni = row.get("q_rev_yoy"), row.get("q_ni_yoy")
    gm_delta = row.get("gm_delta")
    earn_ok = all(_finite(v) and float(v) >= 0.0 for v in (rev_yoy, ni_yoy, q_rev, q_ni))
    if not is_fin:
        earn_ok = earn_ok and _finite(gm_delta) and float(gm_delta) >= -0.03
    add(
        "earnings", "盈利未恶化", earn_ok,
        f"TTM 营收/净利 {_pct_text(rev_yoy)}/{_pct_text(ni_yoy)}；"
        f"最新单季 {_pct_text(q_rev)}/{_pct_text(q_ni)}；毛利率差 {_pp_text(gm_delta)}",
    )
    norm_roe, ocf_ni, debt = row.get("norm_roe"), row.get("ocf_ni"), row.get("debt")
    cycle_pos = row.get("cycle_pos")
    pos_years = row.get("pos_year_ratio")
    ttm_growth = (
        bands is not None and bands.get("primary") == "ttm_pe"
        and _finite(row.get("norm_rev_cagr")) and float(row["norm_rev_cagr"]) >= 0.10
    )
    cycle_ok = ttm_growth or (_finite(cycle_pos) and float(cycle_pos) <= MAX_CYCLE_POS)
    quality_ok = (
        _finite(row.get("ttm_ni")) and float(row["ttm_ni"]) > 0
        and _finite(norm_roe) and float(norm_roe) >= MIN_NORM_ROE
        and _finite(pos_years) and float(pos_years) >= MIN_POS_YEAR_RATIO
    )
    if not is_fin:
        quality_ok = (
            quality_ok and _finite(ocf_ni) and float(ocf_ni) >= MIN_OCF_NI
            and _finite(debt) and float(debt) <= MAX_DEBT
        )
    quality_detail = (
        f"TTM 净利 {_money_text(row.get('ttm_ni'))}；正常化 ROE "
        f"{_pct_text(norm_roe, signed=False)}；盈利年占比 "
        f"{_pct_text(pos_years, signed=False, digits=0)}"
        if is_fin else
        f"TTM 净利 {_money_text(row.get('ttm_ni'))}；正常化 ROE "
        f"{_pct_text(norm_roe, signed=False)}；OCF/NI {_num_text(ocf_ni)}；"
        f"负债 {_pct_text(debt, signed=False)}；盈利年占比 "
        f"{_pct_text(pos_years, signed=False, digits=0)}"
    )
    add(
        "quality", "质量与现金流未坏", quality_ok,
        quality_detail + ("（金融业不套用 OCF/负债阈值）" if is_fin else ""),
    )
    add(
        "cycle", "周期位置不高", cycle_ok,
        ("TTM PE 主锚（长周期成长），不套用周期位置阈值" if ttm_growth
         else f"TTM 净利 / 10 年均值 = {_num_text(cycle_pos)}×（上限 {MAX_CYCLE_POS}×）"),
    )
    ret20_pct = stress.get("ret20_pct")
    add(
        "stress", "处于自身恐慌区", _finite(ret20_pct) and float(ret20_pct) <= STRESS_RET20_PCT,
        f"近 20 日 {_pct_text(stress.get('ret20'))}（自身近 10 年 {_pct_text(ret20_pct, signed=False, digits=0)} 分位）；"
        f"距 250 日高 {_pct_text(stress.get('dd250'))}",
    )
    add(
        "data", "价格带可锚定", bands is not None,
        (bands or {}).get(
            "method",
            "金融业缺少行业专用模型；本版不提供 PB/通用 PE/FCF 价格带"
            if is_fin else "无可用 PE/FCF 估值锚（历史样本不足、持续亏损或缺少现价/股本）",
        ),
    )
    passed = sum(1 for c in checks if c["ok"])
    total = len(checks)
    if bands is None:
        status = "无法锚定"
    elif passed == total:
        status = "条件满足（研究口径）"
    elif passed >= total - 1:
        status = "接近（研究口径）"
    else:
        status = "观察"
    verdict = {
        "status": status, "passed": passed, "total": total,
        "failed": [c["label"] for c in checks if not c["ok"]],
        "condition_met": passed == total and bands is not None,
    }
    return checks, verdict


def build_snapshot(data_dir: Path) -> dict[str, Any]:
    """重算全行业核心、三档价格带与条件清单（研究口径）。"""
    progress_as_of = _progress_as_of(data_dir)
    if not progress_as_of:
        raise ValueError("stock_state_progress 没有 as_of")
    as_of = date.fromisoformat(progress_as_of)
    cores, meta = _select_cores(data_dir, as_of)
    if cores.is_empty():
        return {
            "version": VERSION, "config_hash": config_hash(), "prereg_doc": PREREG_DOC,
            "as_of": progress_as_of, "generated_at": date.today().isoformat(),
                "summary": {"industries": len(meta.get("industries") or []), "cores": 0,
                            "anchorable": 0, "cheap_or_extreme": 0, "conditions_met": 0,
                            "near": 0, "trap_flagged": 0,
                            "missing_industries": meta.get("missing") or [],
                            "zones": {}},
            "market": _market(data_dir, as_of), "cores": [], "caveat": _CAVEAT,
            "trap_gaps": list(TRAP_GAPS), "trap_note": TRAP_NOTE,
            "expectation_note": EXPECT_NOTE,
            "evidence": {"level": "research", "verified": False, "prereg_doc": PREREG_DOC},
        }
    gi = g.load_growth_inputs(data_dir)
    cores = _merge_current_fields(cores, as_of, gi)
    symbols = cores["symbol"].to_list()
    prices = _price_history(data_dir, symbols, as_of)
    metrics = _price_metrics(prices)
    shares = _shares_history(data_dir, symbols)
    holder_yoy = _holder_yoy_map(data_dir, as_of)
    unlocks = _upcoming_unlock_map(data_dir, as_of)
    dilution = _share_dilution_map(shares, as_of)
    rs = gn.rolling_stats(gn.load_annuals(data_dir))
    samples = _valuation_samples(prices, shares, rs, gi["fund"])
    hist_by_symbol: dict[str, pl.DataFrame] = {}
    if samples.height:
        for (sym,), sub in samples.partition_by(["symbol"], as_dict=True).items():
            hist_by_symbol[str(sym)] = sub.with_columns(
                pl.col("date").dt.year().alias("_year")
            )
    method_rows = cores.join(
        (pl.DataFrame([{
            "symbol": s, "price_ret5": m.get("ret5"), "price_ret20": m.get("ret20"),
            "price_ret20_pct": m.get("ret20_pct"), "price_dd250": m.get("dd250"),
            "price_date": m.get("price_date"),
        } for s, m in metrics.items()]))
        if metrics else pl.DataFrame(schema={"symbol": pl.String, "price_ret5": pl.Float64,
                                             "price_ret20": pl.Float64,
                                             "price_ret20_pct": pl.Float64,
                                             "price_dd250": pl.Float64,
                                             "price_date": pl.String}),
        on="symbol", how="left",
    )
    method_rows = method_rows.with_columns(
        pl.when(
            pl.col("ttm_ni").is_not_null() & pl.col("norm_mean_ni").is_not_null()
            & (pl.col("norm_mean_ni") > 0)
        ).then(pl.col("ttm_ni") / pl.col("norm_mean_ni")).otherwise(None).alias("cycle_pos")
    )
    rows: list[dict[str, Any]] = []
    for r in method_rows.iter_rows(named=True):
        sym = str(r["symbol"])
        hist = hist_by_symbol.get(sym)
        if hist is not None:
            hist = hist.with_columns(pl.col("date").dt.year().alias("_year"))
        else:
            hist = samples.head(0).with_columns(pl.col("date").dt.year().alias("_year"))
        bands, _meta, _warnings = _bands(r, hist)
        anchor_reason = None if bands is not None else (_meta.get("reason") or (
            _meta.get("warnings") or [None]
        )[0])
        stress = {
            "ret5": r.get("price_ret5"), "ret20": r.get("price_ret20"),
            "ret20_pct": r.get("price_ret20_pct"), "dd250": r.get("price_dd250"),
            "price_date": r.get("price_date"),
        }
        is_fin = str(r.get("industry") or "") in FINANCIAL_INDUSTRIES
        trap_flags = _trap_flags(
            r, is_fin, holder_yoy.get(sym), unlocks.get(sym.split(".")[0]),
            dilution.get(sym),
        )
        expectations = _expectations(r, is_fin)
        checks, verdict = _conditions(r, bands, stress, is_fin)
        core_stable = _bool(r.get("core_stable"))
        rows.append({
            "industry": r.get("industry"), "symbol": sym, "name": r.get("_name"),
            "state": r.get("state"), "gap_pp": _round(r.get("gap_pp")),
            "mcap": _round(r.get("mcap"), 0), "price": _round(r.get("raw_close"), 2),
            "core": {
                "score": _round(r.get("core_score")),
                "mcap_rank": int(r.get("mcap_rank") or 0),
                "rev_rank": int(r.get("rev_rank") or 0),
                "ni_top3_years": int(r.get("ni_top3_years") or 0),
                "rev_top3_years": int(r.get("rev_top3_years") or 0),
                "years": int(r.get("stable_years") or 0),
                "n_years": int(r.get("n_years") or 0),
                "stable": core_stable,
                "norm_roe": _round(r.get("norm_roe")),
                "norm_ocf_ni": _round(r.get("norm_ocf_ni")),
                "last_rev": _round(r.get("last_rev"), 0),
                "components": {
                    "mcap": _round(r.get("p_mcap")),
                    "revenue": _round(r.get("p_revenue")),
                    "roe": _round(r.get("p_roe")),
                    "ocf": _round(r.get("p_ocf")),
                    "ni_stability": _round(r.get("p_ni_stability")),
                },
            },
            "price_bands": bands,
            "anchor_reason": anchor_reason,
            "trap_flags": trap_flags,
            "expectations": expectations,
            "fundamentals": {
                "ttm_rev": _round(r.get("ttm_rev"), 0),
                "ttm_ni": _round(r.get("ttm_ni"), 0),
                "rev_yoy": _round(r.get("rev_yoy")),
                "ni_yoy": _round(r.get("ni_yoy")),
                "q_rev_yoy": _round(r.get("q_rev_yoy")),
                "q_ni_yoy": _round(r.get("q_ni_yoy")),
                "gm_delta": _round(r.get("gm_delta")),
                "roe": _round(r.get("roe")),
                "ocf_ni": _round(r.get("ocf_ni")),
                "debt": _round(r.get("debt")),
                "norm_roe": _round(r.get("norm_roe")),
                "cycle_pos": _round(
                    (float(r["ttm_ni"]) / float(r["norm_mean_ni"]))
                    if _finite(r.get("ttm_ni")) and _finite(r.get("norm_mean_ni"))
                    and float(r["norm_mean_ni"]) > 0 else None
                ),
                "pos_year_ratio": _round(r.get("pos_year_ratio")),
                "n_years": int(r.get("n_years") or 0),
            },
            "stress": stress,
            "conditions": checks,
            "verdict": verdict,
            "evidence": {
                "level": "research", "verified": False, "prereg_doc": PREREG_DOC,
                "note": "研究口径；规则已预注册，尚未完成前向验证，不构成买入判定",
            },
        })
    summary = {
        "industries": len(meta.get("industries") or []),
        "cores": len(rows),
        "anchorable": sum(1 for x in rows if x["price_bands"] is not None),
        "cheap_or_extreme": sum(
            1 for x in rows
            if (x["price_bands"] or {}).get("zone") in ("cheap", "extreme")
        ),
        "conditions_met": sum(1 for x in rows if x["verdict"]["condition_met"]),
        "near": sum(
            1 for x in rows
            if x["verdict"]["status"] == "接近（研究口径）"
        ),
        "trap_flagged": sum(1 for x in rows if x["trap_flags"]),
        "missing_industries": meta.get("missing") or [],
        "zones": {
            z: sum(1 for x in rows if (x["price_bands"] or {}).get("zone", "unavailable") == z)
            for z in ("extreme", "cheap", "fair", "expensive", "unavailable")
        },
    }
    return {
        "version": VERSION, "config_hash": config_hash(), "prereg_doc": PREREG_DOC,
        "as_of": progress_as_of, "generated_at": date.today().isoformat(),
        "summary": summary, "market": _market(data_dir, as_of),
        "cores": rows, "caveat": _CAVEAT,
        "trap_gaps": list(TRAP_GAPS), "trap_note": TRAP_NOTE,
        "expectation_note": EXPECT_NOTE,
        "evidence": {"level": "research", "verified": False, "prereg_doc": PREREG_DOC},
    }


def refresh_snapshot(data_dir: Path) -> dict[str, Any]:
    """日更：重算行业核心快照并原子落盘（研究产物，不接策略）。"""
    from app.services import industry_core_forward as forward

    payload = build_snapshot(data_dir)
    payload["forward"] = forward.update_ledger(data_dir, payload)
    folder = data_dir / "industry_core"
    folder.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        folder / "latest.json",
        json.dumps(payload, ensure_ascii=False, indent=1, default=str),
    )
    return payload


def empty_snapshot(reason: str, page_as_of: str | None = None) -> dict[str, Any]:
    return {
        "available": False, "reason": reason, "stale": False, "page_as_of": page_as_of,
        "as_of": None, "generated_at": None, "version": VERSION,
        "config_hash": config_hash(), "prereg_doc": PREREG_DOC,
        "summary": {"industries": 0, "cores": 0, "anchorable": 0,
                    "cheap_or_extreme": 0, "conditions_met": 0, "near": 0,
                    "trap_flagged": 0,
                    "missing_industries": [], "zones": {}},
        "market": None, "cores": [], "caveat": "", "evidence": None,
        "trap_gaps": list(TRAP_GAPS), "trap_note": TRAP_NOTE,
        "expectation_note": EXPECT_NOTE,
    }


def load_snapshot(data_dir: Path, page_as_of: str | None = None) -> dict[str, Any]:
    p = data_dir / "industry_core" / "latest.json"
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_snapshot("data/industry_core/latest.json 缺失或不可读", page_as_of)
    if not isinstance(raw, dict) or raw.get("version") != VERSION:
        return empty_snapshot("industry_core/latest.json 版本不匹配或不可读", page_as_of)
    out = dict(raw)
    out["available"] = True
    out["reason"] = None
    out["page_as_of"] = page_as_of
    out["stale"] = bool(page_as_of and raw.get("as_of") != page_as_of)
    return out
