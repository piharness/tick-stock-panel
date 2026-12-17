#!/usr/bin/env python
"""低位潜伏 · 分辨率提升（价格分位 × 死亡过滤）预注册检验。

预注册：`docs/low-position-resolution-prereg-20261217.md`
产出：`data/low_position/resolution.json`（描述性分层 + 预注册叠加判据）。

用法（从 backend/ 目录运行）：
    .venv/Scripts/python.exe -m scripts.low_position_resolution
"""
from __future__ import annotations

import argparse
import bisect
import json
import sys
import time
from datetime import date, datetime
from pathlib import Path

import numpy as np
import polars as pl

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from analysis.build_stock_state_history import (  # noqa: E402
    MIN_DAYS,
    THRESHOLD,
    _load_adj_closed,
)

from app.services.market_lifecycle import Lifecycle  # noqa: E402
from app.services.stock_state import _seg_key  # noqa: E402
from scripts.low_position_baseline import (  # noqa: E402
    SAMPLE_EVERY,
    _gap,
)
from scripts.low_position_conditional import (  # noqa: E402
    _is_st,
    _load_exec,
    _name_map,
)

DEFAULT_DATA_DIR = _REPO_ROOT / "data"
STAGES = ("dt_ready", "bf_early", "bf_ready")
BASE_COST = 0.0020
COSTS = (0.0010, 0.0020, 0.0030)
PRICE_WINDOWS = {"3y": 750, "1y": 250}
MIN_OBS = {"3y": 500, "1y": 120}
REDLINE_MAIN = 3e8
REDLINE_OTHER = 1e8


def _board_redline(symbol: str) -> float:
    code = str(symbol).split(".", 1)[0]
    return REDLINE_MAIN if code.startswith(("60", "00")) else REDLINE_OTHER


def _close_forward(
    closes_by_date: dict[date, float], all_dates: list[date], di: int, h: int = 20
) -> float | None:
    if di + h >= len(all_dates):
        return None
    c0 = closes_by_date.get(all_dates[di])
    c1 = closes_by_date.get(all_dates[di + h])
    if not c0 or not c1 or c0 <= 0 or c1 <= 0:
        return None
    return float(c1 / c0 - 1.0)


def _load_annual(data_dir: Path) -> pl.DataFrame:
    try:
        inc = pl.read_parquet(data_dir / "financials" / "income" / "part.parquet")
        bal = pl.read_parquet(data_dir / "financials" / "balance_sheet" / "part.parquet")
        cf = pl.read_parquet(data_dir / "financials" / "cash_flow" / "part.parquet")
    except (OSError, pl.exceptions.PolarsError):
        return pl.DataFrame()
    inc = inc.filter(
        pl.col("period_end").str.ends_with("12-31") & pl.col("announce_date").is_not_null()
    ).with_columns(pl.col("period_end").str.slice(0, 4).cast(pl.Int32).alias("fy"))
    inc = inc.filter(pl.col("fy") >= 2021).select([
        "symbol", "fy", "announce_date", "revenue", "net_income_attributable",
    ]).rename({"announce_date": "inc_ann"})
    bal = bal.filter(
        pl.col("period_end").str.ends_with("12-31") & pl.col("announce_date").is_not_null()
    ).with_columns(pl.col("period_end").str.slice(0, 4).cast(pl.Int32).alias("fy"))
    bal = bal.filter(pl.col("fy") >= 2021).select([
        "symbol", "fy", "announce_date", "total_equity", "total_assets", "total_liabilities",
    ]).rename({"announce_date": "bal_ann"})
    cf = cf.filter(
        pl.col("period_end").str.ends_with("12-31") & pl.col("announce_date").is_not_null()
    ).with_columns(pl.col("period_end").str.slice(0, 4).cast(pl.Int32).alias("fy"))
    cf = cf.filter(pl.col("fy") >= 2021).select([
        "symbol", "fy", "announce_date", "net_operating_cash_flow",
    ]).rename({"announce_date": "cf_ann"})
    df = inc.join(bal, on=["symbol", "fy"], how="left").join(cf, on=["symbol", "fy"], how="left")
    if df.is_empty():
        return df
    df = df.with_columns([
        pl.col("inc_ann").str.to_date(),
        pl.col("bal_ann").str.to_date(),
        pl.col("cf_ann").str.to_date(),
    ])
    # 利润表/资产负债表/现金流量表是同一份年报一起披露的；三表里 balance_sheet 的
    # announce_date 有明显错位（如 2025-12-31 年报标成 2026-10-24，实际应是 2026-03/04），
    # 所以统一用利润表的公告日作为 known_date，不用 max_horizontal 把可用时点拖到 10 月。
    df = df.with_columns(
        pl.col("inc_ann").alias("known_date"),
        pl.col("symbol").str.to_uppercase(),
    ).sort(["symbol", "fy"])
    df = df.with_columns([
        pl.col("fy").shift(1).over("symbol").alias("prev_fy"),
        pl.col("revenue").shift(1).over("symbol").alias("prev_revenue"),
        pl.col("net_income_attributable").shift(1).over("symbol").alias("prev_ni"),
        pl.col("net_operating_cash_flow").shift(1).over("symbol").alias("prev_ocf"),
    ])
    df = df.with_columns([
        (pl.col("prev_fy") == (pl.col("fy") - 1)).alias("prev_ok"),
        (pl.col("net_income_attributable") <= 0).fill_null(False).alias("loss"),
        (pl.col("net_operating_cash_flow") <= 0).fill_null(False).alias("ocf_neg"),
        (pl.col("total_equity") <= 0).fill_null(False).alias("neg_equity"),
        (pl.col("total_liabilities") / pl.col("total_assets")).alias("debt"),
        (pl.col("net_income_attributable") / pl.col("total_equity")).alias("roe"),
    ])
    df = df.with_columns([
        pl.when(
            pl.col("prev_ok") & (pl.col("prev_revenue") > 0) & (pl.col("revenue").is_not_null())
        ).then(pl.col("revenue") / pl.col("prev_revenue") - 1.0).otherwise(None).alias("revenue_yoy"),
        (pl.col("loss") & (pl.col("prev_ni") <= 0) & pl.col("prev_ok")).alias("loss2"),
        (pl.col("ocf_neg") & (pl.col("prev_ocf") <= 0) & pl.col("prev_ok")).alias("ocf_neg2"),
        pl.struct(["symbol", "revenue", "loss"]).map_elements(
            lambda r: bool(
                r["loss"]
                and r["revenue"] is not None
                and r["revenue"] < _board_redline(r["symbol"])
            ),
            return_dtype=pl.Boolean,
        ).alias("loss_redline"),
        (pl.col("loss") & (pl.col("debt") > 0.8)).alias("debt_loss"),
    ])
    df = df.with_columns(
        (
            pl.col("neg_equity") | pl.col("loss2") | pl.col("loss_redline")
            | pl.col("ocf_neg2") | pl.col("debt_loss")
        ).fill_null(False).alias("distress")
    )
    return df


def _industry_map(data_dir: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        hy = pl.read_parquet(data_dir / "ext_data" / "ext_hy_ths" / "part.parquet")
        for sym, ind in zip(hy["symbol"].to_list(), hy["所属同花顺行业"].to_list(), strict=False):
            if sym and ind:
                out[str(sym).upper()] = str(ind).split("-", 1)[0]
    except (OSError, pl.exceptions.PolarsError, KeyError):
        pass
    try:
        prog = pl.read_parquet(data_dir / "stock_state_progress.parquet")
        for sym, ind in zip(prog["symbol"].to_list(), prog["ind"].to_list(), strict=False):
            if sym and ind:
                out.setdefault(str(sym).upper(), str(ind))
    except (OSError, pl.exceptions.PolarsError, KeyError):
        pass
    return out


def _industry_health(annual: pl.DataFrame, ind_map: dict[str, str], sample_dates: list[date]) -> dict[tuple[str, date], dict]:
    """每个样本日 t、每个行业：用所有股票在 t 时已知的最新年度记录算基本面健康。"""
    if annual.is_empty():
        return {}
    ind_df = pl.DataFrame({
        "symbol": list(ind_map.keys()), "industry": list(ind_map.values()),
    }).with_columns(pl.col("symbol").str.to_uppercase())
    out: dict[tuple[str, date], dict] = {}
    for t in sample_dates:
        snap = (
            annual.filter(pl.col("known_date") <= t)
            .sort(["symbol", "known_date", "fy"])
            .group_by("symbol")
            .last()
            .join(ind_df, on="symbol", how="left")
            .filter(pl.col("industry").is_not_null())
        )
        if snap.is_empty():
            continue
        agg = snap.group_by("industry").agg([
            pl.len().alias("n"),
            pl.col("revenue_yoy").median().alias("median_rev_yoy"),
            pl.col("roe").median().alias("median_roe"),
            pl.col("loss").mean().alias("loss_share"),
        ])
        for r in agg.iter_rows(named=True):
            n = int(r["n"] or 0)
            if n < 5:
                status = "unknown"
            else:
                weak = (
                    (r["median_rev_yoy"] is not None and r["median_roe"] is not None
                     and r["median_rev_yoy"] < 0 and r["median_roe"] < 0)
                    or (r["loss_share"] is not None and r["loss_share"] >= 0.5)
                )
                status = "weak" if weak else "healthy"
            out[(str(r["industry"]), t)] = {
                "status": status,
                "n": n,
                "median_rev_yoy": r["median_rev_yoy"],
                "median_roe": r["median_roe"],
                "loss_share": r["loss_share"],
            }
    return out


def _stats(df: pl.DataFrame, cost: float = BASE_COST) -> dict | None:
    if df.is_empty():
        return None
    gross = df["exec20"]
    excess = gross - df["mkt_exec20"]
    net = gross - cost
    net_excess = excess - cost
    fwd = df["fwd20"].drop_nulls()
    return {
        "n": int(df.height),
        "n_dates": int(df["date"].n_unique()),
        "fwd_median": round(float(fwd.median()), 4) if fwd.len() else None,
        "fwd_win": round(float((fwd > 0).mean()), 4) if fwd.len() else None,
        "gross_median": round(float(gross.median()), 4),
        "gross_win": round(float((gross > 0).mean()), 4),
        "gross_excess_median": round(float(excess.median()), 4),
        "net_median": round(float(net.median()), 4),
        "net_win": round(float((net > 0).mean()), 4),
        "net_excess_median": round(float(net_excess.median()), 4),
        "net_excess_win": round(float((net_excess > 0).mean()), 4),
    }


def _periods(df: pl.DataFrame, key: str, period_filter) -> dict | None:
    sub = df.filter(period_filter)
    if sub.is_empty():
        return None
    base = _stats(sub, BASE_COST)
    if base is None:
        return None
    base["costs"] = {
        f"{c:.3f}": _stats(sub, c) for c in COSTS
    }
    return base


def run(data_dir: Path, sample_every: int = SAMPLE_EVERY) -> dict:
    t0 = time.time()
    k = _load_adj_closed(data_dir)
    all_dates: list[date] = sorted(k["date"].unique().to_list())
    date_idx = {d: i for i, d in enumerate(all_dates)}
    names = _name_map(data_dir)
    ind_map = _industry_map(data_dir)

    records: list[dict] = []
    for sub in k.partition_by("symbol", as_dict=False):
        if sub.height < MIN_DAYS:
            continue
        sub = sub.sort("date")
        sym = str(sub["symbol"][0]).upper()
        if _is_st(names.get(sym)):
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
        dates = sub["date"].to_list()
        closes = sub["adj_close"].to_list()
        close_by_date = dict(zip(dates, closes, strict=False))
        for i in range(0, sub.height, sample_every):
            p = pts[i]
            now = float(closes[i])
            if not now or now <= 0:
                continue
            gap = _gap(
                p.state, now, p.low_px, p.high_px,
                lc.band_up, lc.theta_up, lc.band_dn, lc.theta_dn,
            )
            seg = _seg_key(p.state, gap)
            if seg not in STAGES:
                continue
            d = dates[i]
            di = date_idx[d]
            records.append({
                "symbol": sym,
                "date": d,
                "di": di,
                "stage": seg,
                "fwd20": _close_forward(close_by_date, all_dates, di, 20),
            })

    if not records:
        return {"error": "no records"}
    rows = pl.DataFrame(records).with_columns(
        pl.col("date").cast(pl.Date), pl.col("di").cast(pl.Int64)
    )
    rows = rows.with_columns(pl.col("date").dt.year().alias("year"))

    # 可执行收益（t+1 开盘买 → t+1+20 开盘卖）与信号日成交额/涨停
    exec_df = _load_exec(data_dir, all_dates)
    if exec_df.is_empty():
        return {"error": "no exec data"}
    exec_df = exec_df.with_columns(pl.col("date").cast(pl.Date))
    sig = exec_df.select([
        "symbol", "date", "amount",
        pl.col("consecutive_limit_ups").fill_null(0).cast(pl.Int64).alias("boards"),
    ])
    rows = rows.join(sig, on=["symbol", "date"], how="left")
    opens = (
        exec_df.select(["symbol", "date", "open"])
        .filter(pl.col("open").is_not_null() & (pl.col("open") > 0))
        .with_columns(pl.col("date").replace_strict(date_idx, return_dtype=pl.Int32).cast(pl.Int64).alias("di"))
    )
    entry = opens.with_columns((pl.col("di") - 1).alias("di_sig")).select(["symbol", "di_sig", "open"])
    rows = rows.join(entry.rename({"open": "entry_open"}), left_on=["symbol", "di"], right_on=["symbol", "di_sig"], how="left")
    exit_df = (
        opens.with_columns((pl.col("di") - 21).alias("di_sig"))
        .select(["symbol", "di_sig", "open"]).rename({"open": "exit_open"})
    )
    rows = rows.join(exit_df, left_on=["symbol", "di"], right_on=["symbol", "di_sig"], how="left")
    rows = rows.with_columns((pl.col("exit_open") / pl.col("entry_open") - 1.0).alias("exec20"))
    sample_di = rows["di"].unique().to_list()
    e = (
        opens.with_columns((pl.col("di") - 1).alias("sig"))
        .filter(pl.col("sig").is_in(sample_di)).select(["symbol", "sig", "open"])
    )
    x = (
        opens.with_columns((pl.col("di") - 21).alias("sig"))
        .filter(pl.col("sig").is_in(sample_di))
        .select(["symbol", "sig", pl.col("open").alias("exit_open")])
    )
    pair = e.join(x, on=["symbol", "sig"], how="inner")
    mkt = (
        pair.with_columns((pl.col("exit_open") / pl.col("open") - 1.0).alias("r"))
        .group_by("sig").agg(pl.col("r").mean().alias("mkt_exec20"))
        .with_columns(pl.col("sig").cast(pl.Int64))
    )
    rows = rows.join(mkt, left_on="di", right_on="sig", how="left")

    # 历史价格分位：2020-01 起复权收盘（含 3 年预热）
    hist_files = []
    root = data_dir / "kline_daily_enriched"
    if root.is_dir():
        for p in sorted(root.iterdir()):
            if p.is_dir() and p.name.startswith("date=") and "2020-01-01" <= p.name[5:] <= "2026-12-16":
                f = p / "part.parquet"
                if f.is_file():
                    hist_files.append(str(f))
    pct3y: list[float | None] = []
    pct1y: list[float | None] = []
    if hist_files:
        hist = pl.scan_parquet(hist_files).select(["symbol", "date", "close"]).collect().sort(["symbol", "date"])
        pv = hist.pivot(index="symbol", on="date", values="close", aggregate_function="first")
        cols = [c for c in pv.columns if c != "symbol"]
        col_index = {c: i for i, c in enumerate(cols)}
        sym_index = {s: i for i, s in enumerate(pv["symbol"].to_list())}
        vals = pv.drop("symbol").to_numpy()
        for r in rows.select(["symbol", "date"]).iter_rows(named=True):
            si = sym_index.get(r["symbol"])
            j = col_index.get(str(r["date"]))
            if si is None or j is None:
                pct3y.append(None)
                pct1y.append(None)
                continue
            arr = vals[si]
            v = arr[j]
            if not np.isfinite(v):
                pct3y.append(None)
                pct1y.append(None)
                continue
            out = []
            for _key, win, min_obs in (("3y", 750, 500), ("1y", 250, 120)):
                seg = arr[max(0, j - win + 1): j + 1]
                seg = seg[np.isfinite(seg)]
                if seg.size < min_obs:
                    out.append(None)
                else:
                    out.append(float((seg <= v).mean()))
            pct3y.append(out[0])
            pct1y.append(out[1])
    else:
        pct3y = [None] * rows.height
        pct1y = [None] * rows.height
    rows = rows.with_columns([
        pl.Series("pct3y", pct3y, dtype=pl.Float64),
        pl.Series("pct1y", pct1y, dtype=pl.Float64),
    ])

    # 个股死亡代理：点对点年度财务困境
    annual = _load_annual(data_dir)
    ann_by_sym: dict[str, tuple[list[date], list[dict]]] = {}
    if not annual.is_empty():
        for sym, grp in annual.sort(["symbol", "known_date", "fy"]).group_by("symbol", maintain_order=True):
            recs = grp.to_dicts()
            dates = [r["known_date"] for r in recs]
            ann_by_sym[str(sym[0]).upper()] = (dates, recs)

    def _latest_annual(sym: str, d: date) -> dict | None:
        hit = ann_by_sym.get(sym)
        if not hit:
            return None
        kd, recs = hit
        j = bisect.bisect_right(kd, d) - 1
        if j < 0:
            return None
        return recs[j]

    statuses: list[str] = []
    dist: list[bool | None] = []
    annual_fy: list[int | None] = []
    for r in rows.select(["symbol", "date"]).iter_rows(named=True):
        rec = _latest_annual(r["symbol"], r["date"])
        if rec is None:
            statuses.append("unknown")
            dist.append(None)
            annual_fy.append(None)
        else:
            is_dist = bool(rec.get("distress"))
            statuses.append("distress" if is_dist else "clean")
            dist.append(is_dist)
            annual_fy.append(rec.get("fy"))
    rows = rows.with_columns([
        pl.Series("survivor_status", statuses, dtype=pl.String),
        pl.Series("annual_fy", annual_fy, dtype=pl.Int32),
    ])

    # 行业死亡代理：行业基本面弱化（当前行业映射）
    sample_dates = sorted(set(rows["date"].to_list()))
    ind_health = _industry_health(annual, ind_map, sample_dates)
    ind_status_list: list[str | None] = []
    ind_weak_list: list[bool | None] = []
    for r in rows.select(["symbol", "date"]).iter_rows(named=True):
        ind = ind_map.get(r["symbol"])
        hit = ind_health.get((ind, r["date"])) if ind else None
        if hit is None:
            ind_status_list.append("unknown")
            ind_weak_list.append(None)
        else:
            ind_status_list.append(hit["status"])
            ind_weak_list.append(hit["status"] == "weak")
    rows = rows.with_columns([
        pl.Series("industry", [ind_map.get(s) for s in rows["symbol"].to_list()], dtype=pl.String),
        pl.Series("ind_status", ind_status_list, dtype=pl.String),
    ])

    base = rows.filter(
        (pl.col("amount") >= 1.0e8)
        & (pl.col("boards") == 0)
        & pl.col("exec20").is_not_null()
        & pl.col("mkt_exec20").is_not_null()
    )
    base = base.with_columns([
        pl.when(pl.col("pct3y") <= 0.20).then(pl.lit("le20"))
        .when(pl.col("pct3y") <= 0.50).then(pl.lit("20_50"))
        .when(pl.col("pct3y") < 0.80).then(pl.lit("50_80"))
        .when(pl.col("pct3y") >= 0.80).then(pl.lit("ge80"))
        .otherwise(pl.lit("na")).alias("pct3y_bucket"),
        pl.when(pl.col("pct3y") <= 0.10).then(pl.lit("le10"))
        .when(pl.col("pct3y") >= 0.90).then(pl.lit("ge90"))
        .otherwise(pl.lit("mid")).alias("pct3y_tail"),
        pl.when(pl.col("pct1y") <= 0.20).then(pl.lit("le20"))
        .when(pl.col("pct1y") >= 0.80).then(pl.lit("ge80"))
        .otherwise(pl.lit("mid")).alias("pct1y_bucket"),
    ])

    def pf(year: int):
        return pl.col("year") == year

    def by_year(df: pl.DataFrame) -> dict:
        return {
            "all": _periods(df, "all", pl.lit(True)),
            "2024": _periods(df, "2024", pl.col("year") == 2024),
            "2025": _periods(df, "2025", pl.col("year") == 2025),
            "2026": _periods(df, "2026", pl.col("year") == 2026),
        }

    out: dict = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "window": {
            "start": str(all_dates[0]), "end": str(all_dates[-1]),
            "sample_every": sample_every, "theta": THRESHOLD,
            "price_history_from": "2020-01-02",
            "pct_windows": PRICE_WINDOWS, "pct_min_obs": MIN_OBS,
            "base_cost": BASE_COST, "costs": list(COSTS),
            "elapsed_s": round(time.time() - t0, 1),
        },
        "definitions": {
            "price_pct": "pct3y=当前复权收盘在近750交易日已实现收盘分布中的百分位（≥500有效值）；pct1y=近250日（≥120）",
            "survivor": "latest annual known_date<=t；distress=净资产<=0 | 连续两年归母净利<=0 | 亏损且营收<板块红线 | 连续两年经营现金流<=0 | 亏损且资产负债率>80%",
            "industry": "当前所属同花顺行业第一层；t 时所有股票最新已知年报的行业中位营收同比/ROE/亏损占比；weak=(中位营收同比<0且中位ROE<0)或亏损占比>=0.5；n<5 unknown",
            "execution": "t+1开盘买→t+1+20开盘卖；市场=同日同法全样本等权；成本0.20%（敏感0.10/0.30）",
            "prereg": "docs/low-position-resolution-prereg-20261217.md",
        },
        "base": {},
        "buckets": {},
        "overlays": {},
        "decisions": {},
        "caveat": (
            "每5交易日抽样且样本高度重叠；价格历史从2020-01起，3年分位在早期有预热但窗口≥500；"
            "ST按当前简称、行业按当前分类、财务按年报公告日；H2/指数未进入本轮；"
            "描述性分层与预注册方向性检验，不是显著性结论。"
        ),
    }

    for stage in STAGES:
        sdf = base.filter(pl.col("stage") == stage)
        out["base"][stage] = by_year(sdf)
        out["buckets"][stage] = {
            "pct3y": {k: by_year(sdf.filter(pl.col("pct3y_bucket") == k)) for k in ("le20", "20_50", "50_80", "ge80")},
            "pct3y_tail": {k: by_year(sdf.filter(pl.col("pct3y_tail") == k)) for k in ("le10", "ge90")},
            "pct1y": {k: by_year(sdf.filter(pl.col("pct1y_bucket") == k)) for k in ("le20", "ge80")},
            "survivor": {k: by_year(sdf.filter(pl.col("survivor_status") == k)) for k in ("clean", "distress", "unknown")},
            "industry": {k: by_year(sdf.filter(pl.col("ind_status") == k)) for k in ("healthy", "weak", "unknown")},
        }
        combos = {
            "low20_all": sdf.filter(pl.col("pct3y") <= 0.20),
            "low20_clean": sdf.filter((pl.col("pct3y") <= 0.20) & (pl.col("survivor_status") == "clean")),
            "low20_clean_healthy": sdf.filter(
                (pl.col("pct3y") <= 0.20) & (pl.col("survivor_status") == "clean")
                & (pl.col("ind_status") == "healthy")
            ),
            "low20_distress": sdf.filter((pl.col("pct3y") <= 0.20) & (pl.col("survivor_status") == "distress")),
            "high80_all": sdf.filter(pl.col("pct3y") >= 0.80),
            "high80_clean": sdf.filter((pl.col("pct3y") >= 0.80) & (pl.col("survivor_status") == "clean")),
            "clean_all": sdf.filter(pl.col("survivor_status") == "clean"),
            "ind_healthy": sdf.filter(pl.col("ind_status") == "healthy"),
            "ind_weak": sdf.filter(pl.col("ind_status") == "weak"),
        }
        out["overlays"][stage] = {name: by_year(df) for name, df in combos.items()}

    # 预注册判据
    for stage in STAGES:
        base_y = out["base"][stage]
        for key in ("low20_clean", "low20_clean_healthy", "high80_clean"):
            ov = out["overlays"][stage][key]
            reasons = []
            for y in ("2025", "2026"):
                x = ov.get(y)
                if x is None or x["n"] < 200:
                    reasons.append(f"{y} n<200")
                    continue
                if x["n_dates"] < 10:
                    reasons.append(f"{y} dates<10")
                if not (x["net_excess_median"] > 0):
                    reasons.append(f"{y} base cost 净超额中位≤0")
                if not (x["net_win"] > 0.5):
                    reasons.append(f"{y} 净胜率≤50%")
                c03 = x["costs"].get("0.003")
                if c03 is None or not (c03["net_excess_median"] > 0):
                    reasons.append(f"{y} cost0.30%净超额中位≤0")
            better = 0
            for y in ("2024", "2025", "2026"):
                b = base_y.get(y)
                x = ov.get(y)
                if b and x and x["net_excess_median"] > b["net_excess_median"]:
                    better += 1
            if better < 2:
                reasons.append(f"净超额中位优于同段基准的年度数={better}<2")
            out["decisions"][f"{stage}:{key}"] = {
                "passed": not reasons,
                "reasons": reasons,
                "better_years": better,
            }

    return out


def _write(data_dir: Path, payload: dict) -> Path:
    folder = data_dir / "low_position"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "resolution.json"
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    tmp.replace(target)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="低位潜伏 · 分辨率提升预注册检验")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--sample-every", type=int, default=SAMPLE_EVERY)
    args = parser.parse_args()
    payload = run(args.data_dir, sample_every=max(1, args.sample_every))
    if payload.get("error"):
        raise SystemExit(payload["error"])
    target = _write(args.data_dir, payload)
    print(f"写入 {target} elapsed={payload['window']['elapsed_s']}s")
    for stage in STAGES:
        print(f"\n== {stage} base")
        for y in ("2024", "2025", "2026"):
            x = payload["base"][stage].get(y) or {}
            if x:
                print(f"  {y} n={x['n']} fwd={x['fwd_median']:+.2%} net_ex={x['net_excess_median']:+.2%} win={x['net_win']:.1%}")
        for key in ("low20_clean", "low20_clean_healthy", "high80_clean"):
            ov = payload["overlays"][stage][key]
            line = []
            for y in ("2024", "2025", "2026"):
                x = ov.get(y)
                if x:
                    line.append(f"{y} n={x['n']} net_ex={x['net_excess_median']:+.2%} win={x['net_win']:.1%}")
            print(f"  {key}: " + " | ".join(line))
            print("    ", payload["decisions"][f"{stage}:{key}"])
    print("\npassed:", [k for k, v in payload["decisions"].items() if v["passed"]])


if __name__ == "__main__":
    main()
