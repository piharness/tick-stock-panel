"""低位潜伏 · 周期正常化「好公司好价格」观察清单（v2.2：新增盈利方向第五维，2026-12-23）。

v1（TTM PE）会在周期股上选出「盈利顶部 + 低 PE」的假便宜（如兆易创新 TTM PE 13.6、10 年正常化 PE 162 倍）；
v2 把估值对象换成 **10 年正常化盈利**，v2.1 在此基础上放宽样本量并加滞回；
v2.2 再加 **盈利方向**（单季毛利率同比、连续改善季数、净利/营收同比加速度），
回答「便宜之外，方向是否已经转好」，防止静态低估值的价值陷阱：

- 正常化窗口：信号日 `t` 已知的最近最多 10 个年度报告（年报法定披露截止日次年 4-30），要求
  `n_years ≥ 7`（不足 7 年不入选）；亏损年份照算均值；
- 硬门槛（v2.1）：`mean_ni>0 · pos_year_ratio≥0.7 · norm_roe≥10% · norm_ocf_ni≥0.7 · 负债率≤65% ·
  norm_rev_cagr≥3% · TTM/最新单季不衰退 · 0<norm_pe≤25 · cycle_pos≤1.75 · pct3y≤0.60`；
  股东户数同比移出硬门槛（只作排序因子 + 纸面跟踪警告，>+30% 仅警告，`holder_yoy_warn_max`）；
- 排序：`composite = 0.35×价值 + 0.25×质量 + 0.15×成长 + 0.10×筹码/位置 + 0.15×盈利方向`
  （闸门内组内百分位）；方向四项 = `q_gm_yoy / gm_streak / ni_accel / rev_accel` 等权；
- 滞回榜单（`update_watch_state`，快照与回放共用）：进榜 = 闸门内按 composite 取前 3 个行业互不重复；
  出榜 = 闸门失败或排名 > `EXIT_RANK=6`；状态持久化在 `normalized.json` 的 `watch_state`；
- 纸面跟踪（`normalized_track.json`）：每次进榜记一条；失效线 = 跌破观察前低 / 退出正常化闸门 /
  排名 >6；筹码 >+30% 仅警告；满 60 交易日到期复核；失效不恢复。

口径与 `docs/low-position-normalized-prereg-v2.2-20261223.md` 一致（v2/v2.1 文档为历史）；
页面只读 `data/low_position/normalized.json` + `normalized_track.json`。盘后 reconciler 调
`refresh_snapshot()` 日更截面 + 纸面跟踪（预注册保持冻结）；脚本
`backend/scripts/low_position_normalized.py` 用于手动全量重跑或版本/口径切换。
本模块只产出观察清单与检验摘要，不输出买入判定。
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

from app.services import low_position_growth as g
from app.services.fs_utils import atomic_write_text

VERSION = "norm-low-v2.2-20261223"
PREREG_DOC = "docs/low-position-normalized-prereg-v2.2-20261223.md"
WINDOW = 10
MIN_YEARS = 7
WATCH_N = 3
EXIT_RANK = 6  # 滞回退出线：在闸门内但排名 > 6 即移出观察清单
REVIEW_HORIZON = 60  # 纸面跟踪：满 60 个交易日到期复核
WEIGHTS: dict[str, float] = {"value": 0.35, "quality": 0.25, "growth": 0.15, "chips": 0.10, "direction": 0.15}
LIMITS: dict[str, float] = {
    "min_years": MIN_YEARS,
    "pos_year_ratio_min": 0.7,
    "norm_roe_min": 0.10,
    "norm_ocf_ni_min": 0.7,
    "debt_max": 0.65,
    "norm_rev_cagr_min": 0.03,
    "alive_min": 0.0,
    "norm_pe_max": 25.0,
    "cycle_pos_max": 1.75,
    "pct3y_max": 0.60,
    # 股东户数同比不再做硬门槛：>+30% 只作排序因子与纸面跟踪警告
    "holder_yoy_warn_max": 0.30,
    "exit_rank": EXIT_RANK,
    "amount_min": 1e8,
    "dd250_max": -0.10,
}

GATES_META: tuple[dict[str, str], ...] = (
    {"key": "history", "label": "历史与盈利", "rule": "≥7 个有效年报 · 10 年均净利>0 · 均权益>0 · 盈利年占比≥70%"},
    {"key": "quality", "label": "穿越周期质量", "rule": "正常化 ROE≥10% · 正常化 OCF/NI≥0.7 · 负债率≤65%"},
    {"key": "growth", "label": "长周期成长", "rule": "10 年营收 CAGR≥3% · TTM 营收同比≥0 · 最新单季营收/净利同比≥0"},
    {"key": "value", "label": "正常化估值", "rule": "0 < 正常化 PE(市值/10年均净利) ≤25 · 周期位置(TTM/均净利) ≤1.75"},
    {"key": "chips", "label": "位置与筹码", "rule": "pct3y≤60% · 股东户数同比只作排序/警告（>+30% 标警告，不再硬剔除）"},
    {"key": "direction", "label": "盈利方向（排序，非闸门）", "rule": "单季毛利率同比 · 毛利率连续改善季数 · 单季净利/营收同比加速度；组内百分位等权，缺失按 0"},
    {"key": "hysteresis", "label": "滞回榜单", "rule": "进榜=闸门内按 composite 取前 3 个行业互不重复；出榜=闸门失败或排名>6"},
)

FUNNEL_STEPS: tuple[tuple[str, str, str], ...] = (
    ("pool", "低位池", "三段、非 ST"),
    ("tradeable", "可交易", "非涨停 · 回撤≥10% · 成交额≥1亿"),
    ("history", "有 10 年账", "n_years≥7 · 均净利>0 · 盈利年占比≥70%"),
    ("quality", "穿越周期质量", "正常化 ROE≥10% · OCF/NI≥0.7 · 负债率≤65%"),
    ("growth", "长周期成长", "10年营收CAGR≥3% · TTM/单季不衰退"),
    ("value", "正常化估值", "正常化 PE ≤25 · 周期位置 ≤1.75"),
    ("position", "价格位置", "pct3y≤60%（股东户数只作排序/警告）"),
)

_FIELDS: tuple[str, ...] = (
    "rank", "symbol", "name", "industry", "stage", "state", "gap_pp", "price", "mcap",
    "low_ref", "confirm_rise",
    "pe_ttm", "pb", "norm_pe", "norm_pb", "norm_roe", "norm_ocf_ni", "norm_fcf_yield",
    "cycle_pos", "norm_rev_cagr", "pos_year_ratio", "n_years",
    "rev_yoy", "q_rev_yoy", "q_ni_yoy", "ocf_ni", "debt", "pct3y", "dd250",
    "holders", "holder_yoy", "holder_qoq_pct",
    "q_gm", "q_gm_yoy", "gm_streak", "ni_accel", "rev_accel",
    "composite", "value_sub", "quality_sub", "growth_sub", "chips_sub", "direction_sub",
)


def config_hash() -> str:
    payload = json.dumps(
        {"version": VERSION, "window": WINDOW, "min_years": MIN_YEARS, "limits": LIMITS,
         "weights": WEIGHTS, "watch_n": WATCH_N},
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


# ------------------------------------------------------------------ 年度与股东户数输入


def load_annuals(data_dir: Path, min_year: int = 2006) -> pl.DataFrame:
    """年度（12-31）归母净利 / 营收 / 经营现金流 / 资本开支 / 年末权益；symbol 带交易所后缀。"""
    inc = pl.read_parquet(
        data_dir / "financials" / "income" / "part.parquet",
        columns=["symbol", "period_end", "revenue", "net_income_attributable"],
    )
    cf = pl.read_parquet(
        data_dir / "financials" / "cash_flow" / "part.parquet",
        columns=["symbol", "period_end", "net_operating_cash_flow", "capex"],
    )
    bal = pl.read_parquet(
        data_dir / "financials" / "balance_sheet" / "part.parquet",
        columns=["symbol", "period_end", "total_equity"],
    )

    def norm(d: pl.DataFrame) -> pl.DataFrame:
        return (
            d.with_columns([pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
                            pl.col("period_end").str.to_date()])
            .filter(pl.col("period_end").dt.month() == 12)
            .with_columns(pl.col("period_end").dt.year().alias("year"))
            .filter(pl.col("year") >= min_year)
            .sort(["symbol", "period_end"])
            .unique(subset=["symbol", "year"], keep="last")
        )

    a = norm(inc).select(["symbol", "year", pl.col("revenue").alias("rev"), pl.col("net_income_attributable").alias("ni")])
    b = norm(cf).select(["symbol", "year", pl.col("net_operating_cash_flow").alias("ocf"), pl.col("capex")])
    c = norm(bal).select(["symbol", "year", pl.col("total_equity").alias("eq")])
    return a.join(b, on=["symbol", "year"], how="full", coalesce=True).join(c, on=["symbol", "year"], how="full", coalesce=True)


def rolling_stats(annuals: pl.DataFrame, window: int = WINDOW) -> pl.DataFrame:
    """对每个 (symbol, year) 计算「截至该年报的最近 window 个年度」正常化指标。

    known_date = 年报次年 4-30（法定披露截止日）；回放与快照都用 join_asof(known_date) 取当下已知值。
    """
    rows: list[dict] = []
    for sub in annuals.sort(["symbol", "year"]).partition_by("symbol", as_dict=False):
        years = sub["year"].to_list()
        ni = sub["ni"].to_list()
        rev = sub["rev"].to_list()
        ocf = sub["ocf"].to_list()
        capex = sub["capex"].to_list()
        eq = sub["eq"].to_list()
        sym = sub["symbol"][0]
        for i, y in enumerate(years):
            lo = i - (window - 1)
            sl = slice(max(0, lo), i + 1)
            ni_w = [v for v in ni[sl] if v is not None]
            eq_w = [v for v in eq[sl] if v is not None]
            ocf_w = [v for v in ocf[sl] if v is not None]
            cap_w = [v for v in capex[sl] if v is not None]
            rev_w = [(years[j], rev[j]) for j in range(max(0, lo), i + 1) if rev[j] is not None]
            n = len(ni_w)
            if n == 0:
                continue
            mean_ni = sum(ni_w) / n
            mean_eq = sum(eq_w) / len(eq_w) if eq_w else None
            mean_ocf = sum(ocf_w) / len(ocf_w) if ocf_w else None
            mean_capex = sum(cap_w) / len(cap_w) if cap_w else None
            cagr = None
            if len(rev_w) >= 2 and rev_w[0][1] > 0 and rev_w[-1][1] > 0:
                span = rev_w[-1][0] - rev_w[0][0]
                if span > 0:
                    cagr = (rev_w[-1][1] / rev_w[0][1]) ** (1.0 / span) - 1.0
            rows.append({
                "symbol": sym,
                "year": y,
                "known_date": date(y + 1, 4, 30),
                "n_years": n,
                "pos_year_ratio": sum(1 for v in ni_w if v > 0) / n,
                "norm_mean_ni": mean_ni,
                "norm_mean_eq": mean_eq,
                "norm_mean_ocf": mean_ocf,
                "norm_mean_capex": mean_capex,
                "norm_roe": (mean_ni / mean_eq) if (mean_eq is not None and mean_eq > 0) else None,
                "norm_ocf_ni": (mean_ocf / mean_ni) if (mean_ocf is not None and mean_ni > 0) else None,
                "norm_rev_cagr": cagr,
            })
    return pl.DataFrame(rows).sort(["symbol", "known_date"])


def holder_table(data_dir: Path) -> pl.DataFrame:
    """股东户数同比/环比（已知日 = notice_date；按 symbol 带后缀）。"""
    raw = pl.read_parquet(
        data_dir / "shareholder" / "holder_num" / "part.parquet",
        columns=["code", "period_end", "notice_date", "HOLDER_NUM", "HOLDER_NUM_RATIO"],
    )
    df = (
        raw.with_columns([
            pl.col("period_end").str.to_date(),
            pl.col("notice_date").str.to_date(),
        ])
        .filter(pl.col("notice_date").is_not_null() & (pl.col("notice_date") >= pl.col("period_end")))
        .sort(["code", "period_end"])
    )
    # 用 (code, 月, 日) + 年差 1 做自连接：户数同比 = 本期 / 上年同期 - 1
    df = df.with_columns([pl.col("period_end").dt.month().alias("_m"), pl.col("period_end").dt.day().alias("_d")])
    prev_year = df.select([
        "code", "_m", "_d", (pl.col("period_end").dt.year() + 1).alias("_y"),
        pl.col("HOLDER_NUM").alias("_holders_prev"),
    ])
    df = df.with_columns(pl.col("period_end").dt.year().alias("_y")).join(
        prev_year, on=["code", "_m", "_d", "_y"], how="left"
    )
    df = df.with_columns([
        pl.when(pl.col("_holders_prev") > 0).then(pl.col("HOLDER_NUM") / pl.col("_holders_prev") - 1.0)
        .otherwise(None).alias("holder_yoy"),
        pl.when(pl.col("HOLDER_NUM_RATIO").is_not_null()).then(pl.col("HOLDER_NUM_RATIO") / 100.0)
        .otherwise(None).alias("holder_qoq_pct"),
        pl.col("HOLDER_NUM").alias("holders"),
    ])
    instruments_path = data_dir / "instruments" / "instruments.parquet"
    try:
        inst = pl.read_parquet(instruments_path, columns=["symbol"])
        code_to_symbol = {str(s)[:6]: str(s).upper() for s in inst["symbol"].to_list()}
    except (OSError, pl.exceptions.PolarsError):
        code_to_symbol = {}
    df = df.with_columns(
        pl.col("code").map_elements(lambda c: code_to_symbol.get(str(c)), return_dtype=pl.String).alias("symbol")
    ).filter(pl.col("symbol").is_not_null())
    return (
        df.select(["symbol", pl.col("notice_date").alias("known_date"), "holders", "holder_yoy", "holder_qoq_pct"])
        .filter(pl.col("known_date").is_not_null())
        .sort(["symbol", "known_date"])
        .unique(subset=["symbol", "known_date"], keep="last")
    )


# ------------------------------------------------------------------ 闸门与排序


def norm_gate_expr() -> pl.Expr:
    """v2.1 硬门槛（快照与回放共用；列名统一）。股东户数不再做硬门槛。"""
    lim = LIMITS
    return (
        (pl.col("n_years") >= lim["min_years"])
        & (pl.col("norm_mean_ni") > 0)
        & (pl.col("norm_mean_eq") > 0)
        & (pl.col("pos_year_ratio") >= lim["pos_year_ratio_min"])
        & (pl.col("norm_roe") >= lim["norm_roe_min"])
        & (pl.col("norm_ocf_ni") >= lim["norm_ocf_ni_min"])
        & (pl.col("debt") <= lim["debt_max"])
        & (pl.col("norm_rev_cagr") >= lim["norm_rev_cagr_min"])
        & (pl.col("rev_yoy") >= lim["alive_min"])
        & (pl.col("q_rev_yoy") >= lim["alive_min"])
        & (pl.col("q_ni_yoy") >= lim["alive_min"])
        & (pl.col("norm_pe") > 0)
        & (pl.col("norm_pe") <= lim["norm_pe_max"])
        & (pl.col("cycle_pos") <= lim["cycle_pos_max"])
        & (pl.col("pct3y") <= lim["pct3y_max"])
    ).fill_null(False)


def _pct(col: str, invert: bool = False) -> pl.Expr:
    r = pl.col(col).rank("average", descending=invert)
    n = pl.col(col).is_not_null().sum()
    return (
        pl.when(pl.col(col).is_not_null() & (n > 1))
        .then((r - 1.0) / (n - 1.0))
        .otherwise(None)
    )


def add_composite_norm(df: pl.DataFrame) -> pl.DataFrame:
    value = pl.mean_horizontal([
        _pct("norm_pe", True), _pct("norm_pb", True), _pct("norm_fcf_yield"),
    ])
    quality = pl.mean_horizontal([
        _pct("norm_roe"), _pct("norm_ocf_ni"), _pct("debt", True), _pct("pos_year_ratio"),
    ])
    growth = pl.mean_horizontal([
        _pct("norm_rev_cagr"), _pct("rev_yoy"), _pct("q_rev_yoy"), _pct("q_ni_yoy"),
    ])
    chips = pl.mean_horizontal([
        _pct("holder_yoy", True), _pct("pct3y", True), _pct("dd250", True),
    ])
    direction = pl.mean_horizontal([
        _pct("q_gm_yoy"), _pct("gm_streak"), _pct("ni_accel"), _pct("rev_accel"),
    ])
    out = df.with_columns([
        value.fill_null(0.0).alias("value_sub"),
        quality.fill_null(0.0).alias("quality_sub"),
        growth.fill_null(0.0).alias("growth_sub"),
        chips.fill_null(0.0).alias("chips_sub"),
        direction.fill_null(0.0).alias("direction_sub"),
    ])
    return out.with_columns(
        (
            WEIGHTS["value"] * pl.col("value_sub")
            + WEIGHTS["quality"] * pl.col("quality_sub")
            + WEIGHTS["growth"] * pl.col("growth_sub")
            + WEIGHTS["chips"] * pl.col("chips_sub")
            + WEIGHTS["direction"] * pl.col("direction_sub")
        ).alias("composite")
    ).sort(["composite", "symbol"], descending=[True, False])


def _attach_norm(df: pl.DataFrame, rs: pl.DataFrame, holders: pl.DataFrame, as_of: date) -> pl.DataFrame:
    """把 as-of 的正常化统计与股东户数挂到任意含 symbol/mcap/ttm_ni 的帧上。"""
    rs_asof = (
        rs.filter(pl.col("known_date") <= as_of).sort(["symbol", "known_date"])
        .group_by("symbol").last()
        .select(["symbol", "n_years", "pos_year_ratio", "norm_mean_ni", "norm_mean_eq",
                 "norm_mean_ocf", "norm_mean_capex", "norm_roe", "norm_ocf_ni", "norm_rev_cagr"])
    )
    h_asof = (
        holders.filter(pl.col("known_date") <= as_of).sort(["symbol", "known_date"])
        .group_by("symbol").last().select(["symbol", "holders", "holder_yoy", "holder_qoq_pct"])
    )
    out = df.join(rs_asof, on="symbol", how="left").join(h_asof, on="symbol", how="left")
    return out.with_columns([
        pl.when((pl.col("mcap") > 0) & (pl.col("norm_mean_ni") > 0))
        .then(pl.col("mcap") / pl.col("norm_mean_ni")).otherwise(None).alias("norm_pe"),
        pl.when((pl.col("mcap") > 0) & (pl.col("norm_mean_eq") > 0))
        .then(pl.col("mcap") / pl.col("norm_mean_eq")).otherwise(None).alias("norm_pb"),
        pl.when((pl.col("norm_mean_ni") > 0) & (pl.col("ttm_ni") > 0))
        .then(pl.col("ttm_ni") / pl.col("norm_mean_ni")).otherwise(None).alias("cycle_pos"),
        pl.when((pl.col("mcap") > 0) & (pl.col("norm_mean_ocf").is_not_null()))
        .then((pl.col("norm_mean_ocf") - pl.coalesce([pl.col("norm_mean_capex"), pl.lit(0.0)])) / pl.col("mcap"))
        .otherwise(None).alias("norm_fcf_yield"),
    ])


def _funnel(base: pl.DataFrame) -> list[dict]:
    steps = base
    counts = [{"key": "pool", "label": FUNNEL_STEPS[0][1], "n": 0, "note": FUNNEL_STEPS[0][2]},
              {"key": "tradeable", "label": FUNNEL_STEPS[1][1], "n": int(base.height), "note": FUNNEL_STEPS[1][2]}]
    checks = [
        ("history", (pl.col("n_years") >= LIMITS["min_years"]) & (pl.col("norm_mean_ni") > 0)
         & (pl.col("norm_mean_eq") > 0) & (pl.col("pos_year_ratio") >= LIMITS["pos_year_ratio_min"])),
        ("quality", (pl.col("norm_roe") >= LIMITS["norm_roe_min"]) & (pl.col("norm_ocf_ni") >= LIMITS["norm_ocf_ni_min"])
         & (pl.col("debt") <= LIMITS["debt_max"])),
        ("growth", (pl.col("norm_rev_cagr") >= LIMITS["norm_rev_cagr_min"]) & (pl.col("rev_yoy") >= LIMITS["alive_min"])
         & (pl.col("q_rev_yoy") >= LIMITS["alive_min"]) & (pl.col("q_ni_yoy") >= LIMITS["alive_min"])),
        ("value", (pl.col("norm_pe") > 0) & (pl.col("norm_pe") <= LIMITS["norm_pe_max"])
         & (pl.col("cycle_pos") <= LIMITS["cycle_pos_max"])),
        ("position", (pl.col("pct3y") <= LIMITS["pct3y_max"])),
    ]
    for i, (key, expr) in enumerate(checks, start=2):
        steps = steps.filter(expr.fill_null(False))
        counts.append({"key": key, "label": FUNNEL_STEPS[i][1], "n": int(steps.height), "note": FUNNEL_STEPS[i][2]})
    return counts


def update_watch_state(
    gated_ranked: pl.DataFrame,
    state: dict | None,
    as_of: str,
    cfg_hash: str | None = None,
) -> dict:
    """滞回榜单状态机（快照与回放共用）。

    gated_ranked：当日闸门内、按 composite 降序、带 rank 的帧（列为 `_FIELDS` 子集即可，需含
    symbol/name/industry/rank/composite）。规则：
    - 现有成员：不在当日闸门内或 rank > `EXIT_RANK` → 移出；
    - 用当日排名从高到低补位，跳过榜单里已有的行业（同花顺一级），直到 `WATCH_N` 个；
    - 新进成员记 entered_as_of / entered_rank；被移出后再进榜按新记录处理。
    """
    prev = list((state or {}).get("members") or [])
    rows = {str(r["symbol"]): r for r in gated_ranked.iter_rows(named=True)}
    kept: list[dict] = []
    for m in prev:
        sym = str(m.get("symbol"))
        r = rows.get(sym)
        if r is None:
            continue  # 闸门失败 / 不在低位池
        rank = r.get("rank")
        if rank is None or int(rank) > EXIT_RANK:
            continue  # 跌出滞回线
        kept.append({
            **m,
            "name": r.get("name") or m.get("name"),
            "industry": r.get("industry") or m.get("industry") or "未分类",
            "last_rank": int(rank),
            "last_composite": _round(r.get("composite")),
            "last_as_of": as_of,
        })
    # 行业互不重复同样约束存量成员（行业重分类等边缘情况）：同行业只留排名靠前的那只
    kept.sort(key=lambda k: k.get("last_rank") if k.get("last_rank") is not None else 10**6)
    dedup: list[dict] = []
    seen_industries: set[str] = set()
    for k in kept:
        ind = str(k.get("industry") or "未分类")
        if ind in seen_industries:
            continue
        seen_industries.add(ind)
        dedup.append(k)
    kept = dedup
    used_industries = {str(k.get("industry") or "未分类") for k in kept}
    used_symbols = {str(k.get("symbol")) for k in kept}
    for r in gated_ranked.sort("rank").iter_rows(named=True):
        if len(kept) >= WATCH_N:
            break
        sym = str(r["symbol"])
        ind = str(r.get("industry") or "未分类")
        if sym in used_symbols or ind in used_industries:
            continue
        used_symbols.add(sym)
        used_industries.add(ind)
        kept.append({
            "symbol": sym,
            "name": r.get("name"),
            "industry": ind,
            "entered_as_of": as_of,
            "entered_rank": int(r.get("rank")) if r.get("rank") is not None else None,
            "entered_composite": _round(r.get("composite")),
            "last_rank": int(r.get("rank")) if r.get("rank") is not None else None,
            "last_composite": _round(r.get("composite")),
            "last_as_of": as_of,
        })
    kept.sort(key=lambda k: (k.get("last_rank") if k.get("last_rank") is not None else 10**6))
    return {
        "as_of": as_of,
        "config_hash": cfg_hash,
        "watch_n": WATCH_N,
        "exit_rank": EXIT_RANK,
        "members": kept,
    }


def build_snapshot_full(data_dir: Path, state: dict | None = None) -> tuple[dict, pl.DataFrame, pl.DataFrame]:
    """当前截面：复用 v1 的全市场指标帧（含 pct3y / dd250 / 单季同比 / low_ref），再挂正常化与筹码。

    返回 (snapshot, frame, gated_ranked)：frame = 低位池可交易帧（含 rank 列），供纸面跟踪评估用；
    gated_ranked = 闸门内、按 composite 排序带 rank 的帧。watchlist 按滞回状态机从 gated 中取。
    """
    v1, df = g.build_snapshot(data_dir)
    as_of = date.fromisoformat(str(v1["as_of"]))
    base = df.filter(
        pl.col("_in_low_pool") & (~pl.col("is_st")) & (pl.col("boards") == 0)
        & (pl.col("amount") >= LIMITS["amount_min"]) & (pl.col("dd250") <= LIMITS["dd250_max"])
    )
    rs = rolling_stats(load_annuals(data_dir))
    holders = holder_table(data_dir)
    frame = _attach_norm(base, rs, holders, as_of)
    funnel = _funnel(frame)
    funnel[0]["n"] = int(v1["universe"]["n"])
    gated = frame.filter(norm_gate_expr())
    gated = add_composite_norm(gated).with_row_index("rank", offset=1)
    frame = frame.join(gated.select(["symbol", "rank", "composite"]), on="symbol", how="left")
    cfg = config_hash()
    state_out = update_watch_state(gated, state, str(as_of), cfg)
    watch_symbols = [m["symbol"] for m in state_out["members"]]
    watch = gated.filter(pl.col("symbol").is_in(watch_symbols)) if watch_symbols else gated.head(0)
    watch = watch.sort("rank") if watch.height else watch
    fields = tuple(c for c in _FIELDS if c in gated.columns)
    snap = {
        "version": VERSION,
        "config_hash": cfg,
        "prereg_doc": PREREG_DOC,
        "as_of": str(as_of),
        "generated_at": date.today().isoformat(),
        "universe": {"label": "低位池（三段、非 ST）", "n": int(v1["universe"]["n"])},
        "funnel": funnel,
        "screened_count": int(gated.height),
        "screened": [{k: _round(r.get(k)) for k in fields} for r in gated.iter_rows(named=True)],
        "watchlist": [{k: _round(r.get(k)) for k in fields} for r in watch.iter_rows(named=True)],
        "watch_state": state_out,
        "hysteresis": {"entry_rank": WATCH_N, "exit_rank": EXIT_RANK, "watch_n": WATCH_N},
        "gates": [dict(x) for x in GATES_META],
        "weights": WEIGHTS,
        "limits": LIMITS,
        "window": {"years": WINDOW, "min_years": MIN_YEARS},
        "review_horizon": REVIEW_HORIZON,
        "watch_rule": (
            f"滞回：进榜=闸门内按 composite 取前 {WATCH_N} 个行业互不重复；"
            f"出榜=闸门失败或排名>{EXIT_RANK}；每日复核"
        ),
        "caveat": (
            "v2.2 = v2.1 门槛（正常化 PE、质量/成长/位置、滞回榜单，股东户数只作排序/警告）"
            " + 盈利方向第五维（单季毛利率同比/连续改善季数/净利与营收同比加速度，组内百分位等权，缺失按 0）。"
            "方向是排序维度、不是硬门槛；预注册检验通过前只作观察清单，不是买入判定。"
        ),
    }
    return snap, frame, gated


def build_snapshot(data_dir: Path, state: dict | None = None) -> dict:
    return build_snapshot_full(data_dir, state)[0]


# ------------------------------------------------------------------ 纸面跟踪（normalized_track.json）

_EMPTY_TRACK: dict = {"version": 1, "config_hash": None, "review_horizon": REVIEW_HORIZON, "entries": []}


def empty_track() -> dict:
    return dict(_EMPTY_TRACK)


def load_track(data_dir: Path) -> dict:
    p = data_dir / "low_position" / "normalized_track.json"
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_track()
    if not isinstance(raw, dict) or not isinstance(raw.get("entries"), list):
        return empty_track()
    return raw


def _check(key: str, label: str, ok: bool, detail: str) -> dict:
    return {"key": key, "label": label, "ok": ok, "detail": detail}


def evaluate_track_entry(
    entry: dict,
    row: dict | None,
    holding_days: int,
    return_since: float | None,
    as_of: str,
) -> dict:
    """纸面跟踪检查（只记录、不是买卖信号）：

    - 前低：现价 < 建仓时估算的观察前低 `entry_low` → 失效；
    - 闸门：当日不在正常化闸门内 → 失效；
    - 滞回：在闸门内但排名 > `EXIT_RANK` → 失效（与榜单的移出规则一致）；
    - 筹码：`holder_yoy > +30%` → 检查失败但只警告、不移出；
    - 持有 ≥ 60 交易日 → `matured`（到期复核，非失效）。
    """
    checks: list[dict] = []
    invalid: list[str] = []
    if row is None:
        return {
            "status": "tracking",
            "status_reason": "当前截面无该标的数据（停牌/退市/未匹配），保留待复核",
            "holding_days": int(holding_days),
            "return_since": return_since,
            "last_eval_as_of": as_of,
            "checks": [],
        }
    price = _num(row.get("price"))
    entry_low = _num(entry.get("entry_low"))
    if entry_low is not None and price is not None:
        broke = price < entry_low
        checks.append(_check("low", "前低", not broke, f"现价 {price:.2f} {'<' if broke else '≥'} 观察前低 {entry_low:.2f}"))
        if broke:
            invalid.append("跌破观察前低")
    in_gate = row.get("rank") is not None
    if in_gate:
        rank = int(row["rank"])
        checks.append(_check("gate", "闸门", True, "仍在正常化闸门内"))
        if rank > EXIT_RANK:
            checks.append(_check("rank", "滞回", False, f"排名 {rank} > {EXIT_RANK}"))
            invalid.append(f"跌出滞回线（排名>{EXIT_RANK}）")
        else:
            checks.append(_check("rank", "滞回", True, f"排名 {rank} ≤ {EXIT_RANK}"))
    else:
        checks.append(_check("gate", "闸门", False, "不在正常化闸门内"))
        invalid.append("退出正常化闸门")
    hy = _num(row.get("holder_yoy"))
    if hy is not None:
        warn = hy > LIMITS["holder_yoy_warn_max"]
        checks.append(_check("chips", "筹码", not warn, f"股东户数同比 {hy:+.1%}" + ("（仅警告，不移出）" if warn else "")))
    if invalid:
        status, reason = "invalid", "；".join(dict.fromkeys(invalid))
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


def update_track(
    data_dir: Path,
    snapshot: dict,
    frame: pl.DataFrame,
    prices: pl.DataFrame,
    track: dict,
) -> dict:
    """把当前滞回观察清单落成纸面记录，并重算每条未失效记录的检查与复权收益。"""
    as_of = snapshot["as_of"]
    try:
        dates: list[date] = sorted(pl.read_parquet(data_dir / "stock_state_history.parquet", columns=["date"])["date"].to_list())
    except (OSError, pl.exceptions.PolarsError):
        dates = []
    entries: list[dict] = list(track.get("entries") or [])
    by_id = {e.get("id"): i for i, e in enumerate(entries)}
    rows_by_symbol = {str(r["symbol"]): r for r in frame.iter_rows(named=True)}
    members = {m["symbol"]: m for m in (snapshot.get("watch_state") or {}).get("members", [])}

    for w in snapshot.get("watchlist") or []:
        sym = w["symbol"]
        eid = f"{as_of}:{sym}"
        if eid in by_id:
            continue
        m = members.get(sym) or {}
        entries.append({
            "id": eid,
            "symbol": sym,
            "name": w.get("name"),
            "industry": w.get("industry"),
            "config_hash": snapshot.get("config_hash"),
            "added_as_of": as_of,
            "added_rank": w.get("rank"),
            "added_composite": w.get("composite"),
            "entered_as_of": m.get("entered_as_of", as_of),
            "entry_state": w.get("state"),
            "entry_stage": w.get("stage"),
            "entry_price": w.get("price"),
            "entry_low": w.get("low_ref"),
            "entry_gap_pp": w.get("gap_pp"),
            "entry_metrics": {
                "norm_pe": w.get("norm_pe"), "cycle_pos": w.get("cycle_pos"),
                "norm_roe": w.get("norm_roe"), "norm_ocf_ni": w.get("norm_ocf_ni"),
                "norm_rev_cagr": w.get("norm_rev_cagr"), "pe_ttm": w.get("pe_ttm"),
                "holder_yoy": w.get("holder_yoy"), "pct3y": w.get("pct3y"), "dd250": w.get("dd250"),
                "direction_sub": w.get("direction_sub"), "q_gm_yoy": w.get("q_gm_yoy"),
                "gm_streak": w.get("gm_streak"), "ni_accel": w.get("ni_accel"),
                "rev_accel": w.get("rev_accel"),
            },
            "status": "tracking",
            "status_reason": None,
            "holding_days": 0,
            "return_since": 0.0,
            "last_eval_as_of": as_of,
            "checks": [],
        })

    pmap: dict[str, dict[date, float]] = {}
    syms = [e["symbol"] for e in entries]
    if syms and prices is not None:
        for r in prices.filter(pl.col("symbol").is_in(syms)).iter_rows(named=True):
            pmap.setdefault(str(r["symbol"]), {})[r["date"]] = float(r["adj_close"])

    for e in entries:
        e.setdefault("config_hash", snapshot.get("config_hash"))
        if e.get("status") == "invalid":
            continue
        sym = e["symbol"]
        added = e.get("added_as_of")
        row = rows_by_symbol.get(sym)
        holding = g._trading_days_between(dates, added, as_of) if added and dates else 0
        ret = None
        pm = pmap.get(sym, {})
        try:
            p0 = pm.get(date.fromisoformat(str(added)))
            p1 = pm.get(date.fromisoformat(str(as_of)))
            if p0 and p1 and p0 > 0:
                ret = p1 / p0 - 1.0
        except ValueError:
            ret = None
        e.update(evaluate_track_entry(e, row, holding, ret, as_of))

    return {
        "version": 1,
        "config_hash": snapshot.get("config_hash"),
        "review_horizon": REVIEW_HORIZON,
        "entries": entries,
    }


# ------------------------------------------------------------------ 日更落盘


def read_artifact(data_dir: Path) -> dict | None:
    """读取上一版 normalized.json（缺失/不可读/非对象 → None）。"""
    p = data_dir / "low_position" / "normalized.json"
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def persist_snapshot(data_dir: Path, snapshot: dict, frame: pl.DataFrame) -> dict:
    """把当前截面与纸面跟踪账本原子落盘；返回带 tracking 的 snapshot。"""
    track = load_track(data_dir)
    years = [str(snapshot["as_of"])[:4]] + [
        str(e.get("added_as_of"))[:4] for e in track.get("entries") or [] if e.get("added_as_of")
    ]
    prices = g.load_adj_prices(data_dir, start=f"{min(years)}-01")
    track = update_track(data_dir, snapshot, frame, prices, track)
    out = {
        **snapshot,
        "tracking": {
            "entries": track["entries"],
            "review_horizon": track["review_horizon"],
            "config_hash": track.get("config_hash"),
        },
    }
    folder = data_dir / "low_position"
    folder.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        folder / "normalized.json",
        json.dumps(out, ensure_ascii=False, indent=1, default=str),
    )
    atomic_write_text(
        folder / "normalized_track.json",
        json.dumps(track, ensure_ascii=False, indent=1, default=str),
    )
    return out


def refresh_snapshot(data_dir: Path) -> dict:
    """盘后自动日更：重算正常化清单截面与纸面跟踪，预注册结论保持冻结。"""
    prev = read_artifact(data_dir)
    state = (
        prev.get("watch_state")
        if isinstance(prev, dict) and prev.get("version") == VERSION
        else None
    )
    snapshot, frame, _gated = build_snapshot_full(data_dir, state)
    snapshot = g.freeze_prereg(prev, snapshot)
    return persist_snapshot(data_dir, snapshot, frame)


# ------------------------------------------------------------------ 产物读取


def empty_normalized(reason: str, as_of: str | None = None) -> dict:
    return {
        "available": False, "reason": reason, "stale": False, "as_of": as_of, "generated_at": None,
        "version": VERSION, "config_hash": config_hash(), "prereg_doc": PREREG_DOC,
        "universe": None, "funnel": [], "screened_count": 0, "screened": [], "watchlist": [],
        "watch_state": {"members": []}, "hysteresis": {"entry_rank": WATCH_N, "exit_rank": EXIT_RANK, "watch_n": WATCH_N},
        "gates": [], "weights": WEIGHTS, "limits": LIMITS, "window": {"years": WINDOW, "min_years": MIN_YEARS},
        "review_horizon": REVIEW_HORIZON, "watch_rule": "", "prereg": None,
        "tracking": {"entries": [], "review_horizon": REVIEW_HORIZON}, "caveat": "",
    }


def load_normalized(data_dir: Path, page_as_of: str | None = None) -> dict:
    p = data_dir / "low_position" / "normalized.json"
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_normalized("data/low_position/normalized.json 缺失或不可读", page_as_of)
    if not isinstance(payload, dict) or payload.get("version") != VERSION:
        return empty_normalized("normalized.json 版本不匹配或不可读", page_as_of)
    out = dict(payload)
    out["available"] = True
    out["reason"] = None
    out["stale"] = bool(page_as_of and payload.get("as_of") != page_as_of)
    out["prereg"] = payload.get("prereg")
    tr = payload.get("tracking")
    out["tracking"] = tr if isinstance(tr, dict) and isinstance(tr.get("entries"), list) else {
        "entries": [], "review_horizon": REVIEW_HORIZON,
    }
    out["watch_state"] = payload.get("watch_state") or {"members": []}
    out["hysteresis"] = payload.get("hysteresis") or {"entry_rank": WATCH_N, "exit_rank": EXIT_RANK, "watch_n": WATCH_N}
    return out
