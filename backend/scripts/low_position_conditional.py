#!/usr/bin/env python
"""低位潜伏 · 条件基线 + 预注册筛选 + walk-forward/成本检验。

预注册文档：`docs/low-position-prereg-20261217.md`（本脚本按它固定实现，不调参）。

产出：`data/low_position/conditional.json`
  - conditional: stage × 指数五态 / H2 翻档 / 早批-落后批 的 5/20/60 日描述性基线；
  - combos: 7 个预注册组合的分年度可执行毛收益/净收益/超额（成本 0.10/0.20/0.30%）；
  - walk_forward: 2025、2026 两个折叠的选择与测试结果；
  - decision: 是否通过（通过才谈接策略/监控）。

用法（从 backend/ 目录运行）：
    .venv/Scripts/python.exe -m scripts.low_position_conditional
"""
from __future__ import annotations

import argparse
import bisect
import json
import math
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from analysis.build_stock_state_history import (  # noqa: E402
    MIN_DAYS,
    THRESHOLD,
    _load_adj_closed,
)

from app.services import market_lifecycle  # noqa: E402
from app.services.market_lifecycle import Lifecycle  # noqa: E402
from app.services.stock_state import _events, _seg_key  # noqa: E402
from scripts.low_position_baseline import (  # noqa: E402
    HORIZONS,
    SAMPLE_EVERY,
    _gap,
    _stat,
)

DEFAULT_DATA_DIR = _REPO_ROOT / "data"
STAGES = ("dt_ready", "bf_early", "bf_ready")
H2_HORIZON_DAYS = 20          # 自然日（与 stock_state.hypotheses 一致）
H2_CLEAN_MAX = 0.15
H2_REVERT_MIN = 0.57
H2_MIN_EARLY = 30
H2_ACTIVE_AGE_TD = 30         # 交易日
INDEX_SYMBOLS = {"sse": "000001.SH", "csi500": "000905.SH"}
BASE_COST = 0.0020
COSTS = (0.0010, 0.0020, 0.0030)
MIN_TRAIN_N = 200
MIN_TRAIN_DATES = 10
MIN_TEST_N = 200
MIN_TEST_DATES = 10

COMBO_DESCRIPTIONS = {
    "dt_liq": "左侧临界 + 成交额≥1亿 + 非涨停",
    "dt_idx": "左侧临界 + 成交额≥1亿 + 非涨停 + 上证五态∈{底部形成,上行}",
    "bf_early_liq": "底部早段 + 成交额≥1亿 + 非涨停",
    "bf_early_h2": "底部早段 + 成交额≥1亿 + 非涨停 + H2 low_revert（已完成窗、age≤30交易日）",
    "bf_early_early": "底部早段 + 成交额≥1亿 + 非涨停 + 批次=早批",
    "bf_early_late": "底部早段 + 成交额≥1亿 + 非涨停 + 批次=落后批",
    "bf_ready_idx": "确认前夜 + 成交额≥1亿 + 非涨停 + 上证五态∈{底部形成,上行}",
}


def _is_st(name: str | None) -> bool:
    text = (name or "").strip().upper()
    return text.startswith("ST") or text.startswith("*ST") or "退" in text


def _name_map(data_dir: Path) -> dict[str, str]:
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


def _index_state_map(data_dir: Path, symbol: str) -> dict[str, str]:
    """指数逐日五态（与 /lifecycle 同一个 Lifecycle，θ=25%）。"""
    try:
        frame = market_lifecycle._load(data_dir, symbol)
    except (OSError, ValueError, pl.exceptions.PolarsError):
        return {}
    if frame is None or frame.height < 500:
        return {}
    lc = Lifecycle(symbol, frame, THRESHOLD, with_stats=False)
    return {str(d)[:10]: p.state for d, p in zip(lc.dates, lc.points, strict=False)}


def _h2_waves(data_dir: Path, all_dates: list[date]) -> list[dict]:
    """波 + H2 早批翻回率（只用事件表；完成窗=波首+20自然日）。"""
    try:
        tr = pl.read_parquet(data_dir / "stock_state_transitions.parquet")
        ev = pl.read_parquet(data_dir / "stock_state_events.parquet").with_columns(
            pl.col("date").str.to_date()
        )
    except (OSError, pl.exceptions.PolarsError):
        return []
    out: list[dict] = []
    for w in _events(tr):
        first = date.fromisoformat(w["first_date"])
        early = set(ev.filter(
            (pl.col("to") == "bottom_forming") & (pl.col("from") == "downtrend")
            & (pl.col("date") >= first - timedelta(days=2))
            & (pl.col("date") <= first + timedelta(days=3))
        )["symbol"].to_list())
        if len(early) < H2_MIN_EARLY:
            continue
        hz = first + timedelta(days=H2_HORIZON_DAYS)
        reverted = set(ev.filter(
            (pl.col("symbol").is_in(list(early))) & (pl.col("to") == "downtrend")
            & (pl.col("date") > first + timedelta(days=3))
            & (pl.col("date") <= hz)
        )["symbol"].to_list())
        rate = len(reverted) / len(early)
        kind = "low_revert" if rate <= H2_CLEAN_MAX else (
            "high_revert" if rate >= H2_REVERT_MIN else "mid"
        )
        avail_date = hz
        avail_idx = bisect.bisect_left(all_dates, avail_date)
        out.append({
            "first_date": first,
            "first_iso": w["first_date"],
            "verdict": w["verdict"],
            "early_n": len(early),
            "revert_rate": round(rate, 4),
            "kind": kind,
            "window_end": hz.isoformat(),
            "avail_idx": avail_idx,
        })
    return out


def _h2_by_day(n_all: int, waves: list[dict]) -> tuple[list[str | None], list[str | None], list[str | None]]:
    """每个交易日的「最近已完成 H2 标签」（只看已完成窗）+ age + 波首。"""
    kinds: list[str | None] = [None] * n_all
    ages: list[str | None] = [None] * n_all
    wvs: list[str | None] = [None] * n_all
    completed = sorted(
        (w for w in waves if w["avail_idx"] < n_all and w["kind"]),
        key=lambda w: w["avail_idx"],
    )
    for i, w in enumerate(completed):
        start = w["avail_idx"]
        end = completed[i + 1]["avail_idx"] if i + 1 < len(completed) else n_all
        for di in range(start, end):
            kinds[di] = w["kind"]
            ages[di] = str(di - start)
            wvs[di] = w["first_iso"]
    return kinds, ages, wvs


def _batch_for_since(since: date, waves: list[dict]) -> tuple[str, str | None]:
    for w in waves:
        f = w["first_date"]
        if f - timedelta(days=2) <= since <= f + timedelta(days=3):
            return "early", w["first_iso"]
    for w in waves:
        f = w["first_date"]
        if f + timedelta(days=3) < since <= f + timedelta(days=20):
            return "late", w["first_iso"]
    return "other", None


def _load_exec(data_dir: Path, all_dates: list[date]) -> pl.DataFrame:
    files = [
        str(data_dir / "kline_daily_enriched" / f"date={d.isoformat()}" / "part.parquet")
        for d in all_dates
    ]
    files = [f for f in files if Path(f).is_file()]
    if not files:
        return pl.DataFrame()
    df = pl.scan_parquet(files).select([
        "symbol", "date", "open", "close", "amount", "consecutive_limit_ups",
    ]).collect()
    if df.is_empty():
        return df
    return (
        df.with_columns(pl.col("symbol").cast(pl.Utf8).str.to_uppercase())
        .unique(subset=["symbol", "date"], keep="first")
        .sort(["symbol", "date"])
    )


def _mkt_fwd_series(all_dates: list[date], data_dir: Path) -> tuple[list[float], int]:
    ew = pl.read_parquet(
        data_dir / "stock_state_history.parquet", columns=["date", "ew_ret"]
    ).sort("date")
    ew_map = {
        str(r["date"]): (r["ew_ret"] if r["ew_ret"] is not None else 0.0)
        for r in ew.iter_rows(named=True)
    }
    n = len(all_dates)
    log = [0.0] * (n + 1)
    for i, d in enumerate(all_dates):
        log[i + 1] = log[i] + math.log1p(ew_map.get(d.isoformat(), 0.0))
    return log, n


def _close_fwd(closes_by_date: dict[date, float], all_dates: list[date], di: int, h: int) -> float | None:
    if di + h >= len(all_dates):
        return None
    c0 = closes_by_date.get(all_dates[di])
    c1 = closes_by_date.get(all_dates[di + h])
    if not c0 or not c1 or c0 <= 0 or c1 <= 0:
        return None
    return float(c1 / c0 - 1.0)


def _combo_stats(df: pl.DataFrame, cost: float) -> dict | None:
    if df.is_empty():
        return None
    gross = df["exec20"]
    excess = df["exec20"] - df["mkt_exec20"]
    net = gross - cost
    net_excess = excess - cost
    return {
        "n": int(df.height),
        "n_dates": int(df["date"].n_unique()),
        "gross_median": round(float(gross.median()), 4),
        "gross_mean": round(float(gross.mean()), 4),
        "gross_win": round(float((gross > 0).mean()), 4),
        "excess_median": round(float(excess.median()), 4),
        "excess_win": round(float((excess > 0).mean()), 4),
        "net_median": round(float(net.median()), 4),
        "net_win": round(float((net > 0).mean()), 4),
        "net_excess_median": round(float(net_excess.median()), 4),
        "net_excess_win": round(float((net_excess > 0).mean()), 4),
    }


def _combo_mask(df: pl.DataFrame, key: str) -> pl.DataFrame:
    base = (
        (pl.col("amount") >= 1.0e8)
        & (pl.col("boards").fill_null(0) == 0)
        & pl.col("exec20").is_not_null()
        & pl.col("mkt_exec20").is_not_null()
    )
    if key == "dt_liq":
        return df.filter(base & (pl.col("stage") == "dt_ready"))
    if key == "dt_idx":
        return df.filter(
            base & (pl.col("stage") == "dt_ready")
            & pl.col("sse_state").is_in(["bottom_forming", "uptrend"])
        )
    if key == "bf_early_liq":
        return df.filter(base & (pl.col("stage") == "bf_early"))
    if key == "bf_early_h2":
        return df.filter(base & (pl.col("stage") == "bf_early") & (pl.col("h2_bucket") == "low_revert"))
    if key == "bf_early_early":
        return df.filter(base & (pl.col("stage") == "bf_early") & (pl.col("batch") == "early"))
    if key == "bf_early_late":
        return df.filter(base & (pl.col("stage") == "bf_early") & (pl.col("batch") == "late"))
    if key == "bf_ready_idx":
        return df.filter(
            base & (pl.col("stage") == "bf_ready")
            & pl.col("sse_state").is_in(["bottom_forming", "uptrend"])
        )
    raise KeyError(key)


def run_conditional(data_dir: Path, sample_every: int = SAMPLE_EVERY) -> dict:
    t0 = time.time()
    k = _load_adj_closed(data_dir)
    all_dates: list[date] = sorted(k["date"].unique().to_list())
    date_idx = {d: i for i, d in enumerate(all_dates)}
    n_all = len(all_dates)
    names = _name_map(data_dir)
    sse_map = _index_state_map(data_dir, INDEX_SYMBOLS["sse"])
    csi_map = _index_state_map(data_dir, INDEX_SYMBOLS["csi500"])
    waves = _h2_waves(data_dir, all_dates)
    h2_kinds, h2_ages, h2_wvs = _h2_by_day(n_all, waves)
    mkt_log, _ = _mkt_fwd_series(all_dates, data_dir)

    def mkt_fwd(di: int, h: int) -> float | None:
        j = di + h
        if j >= n_all:
            return None
        return math.expm1(mkt_log[j + 1] - mkt_log[di + 1])

    batch_cache: dict[date, tuple[str, str | None]] = {}

    records: list[dict] = []
    skipped_st = 0
    for sub in k.partition_by("symbol", as_dict=False):
        if sub.height < MIN_DAYS:
            continue
        sub = sub.sort("date")
        sym = str(sub["symbol"][0]).upper()
        if _is_st(names.get(sym)):
            skipped_st += 1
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
            since = dates[p.since_index]
            if p.state == "bottom_forming":
                if since not in batch_cache:
                    batch_cache[since] = _batch_for_since(since, waves)
                batch, bwave = batch_cache[since]
            else:
                batch, bwave = "na", None
            kind = h2_kinds[di]
            age = int(h2_ages[di]) if h2_ages[di] is not None else None
            h2_bucket = kind if (kind and age is not None and age <= H2_ACTIVE_AGE_TD) else (
                "stale" if kind else "none"
            )
            row = {
                "symbol": sym,
                "date": d,
                "di": di,
                "stage": seg,
                "gap_pp": gap,
                "sse_state": sse_map.get(str(d)),
                "csi_state": csi_map.get(str(d)),
                "h2_kind": kind,
                "h2_age_td": age,
                "h2_wave": h2_wvs[di],
                "h2_bucket": h2_bucket,
                "batch": batch,
                "batch_wave": bwave,
                "since": since,
            }
            ok = False
            for h in HORIZONS:
                fwd = _close_fwd(close_by_date, all_dates, di, h)
                mf = mkt_fwd(di, h)
                if fwd is not None:
                    ok = True
                row[f"fwd{h}"] = fwd
                row[f"exc{h}"] = (fwd - mf) if (fwd is not None and mf is not None) else None
            if ok:
                records.append(row)

    if not records:
        return {"error": "no records"}

    rows = pl.DataFrame(records).with_columns(pl.col("date").cast(pl.Date), pl.col("di").cast(pl.Int64))
    rows = rows.with_columns(pl.col("date").dt.year().alias("year"))

    # 可执行价格：t+1 开盘买入、t+1+h 开盘卖出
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
    rows = rows.join(
        entry.rename({"open": "entry_open"}), left_on=["symbol", "di"], right_on=["symbol", "di_sig"], how="left"
    )
    sample_di = rows["di"].unique().to_list()
    for h in HORIZONS:
        exit_df = (
            opens.with_columns((pl.col("di") - (1 + h)).alias("di_sig"))
            .select(["symbol", "di_sig", "open"])
            .rename({"open": f"exit_open_{h}"})
        )
        rows = rows.join(
            exit_df, left_on=["symbol", "di"], right_on=["symbol", "di_sig"], how="left"
        )
        rows = rows.with_columns(
            (pl.col(f"exit_open_{h}") / pl.col("entry_open") - 1.0).cast(pl.Float64).alias(f"exec{h}")
        )
        # 等权市场同口径（同日同法，所有有 entry/exit 的股票）
        e = (
            opens.with_columns((pl.col("di") - 1).alias("sig"))
            .filter(pl.col("sig").is_in(sample_di))
            .select(["symbol", "sig", "open"])
        )
        x = (
            opens.with_columns((pl.col("di") - (1 + h)).alias("sig"))
            .filter(pl.col("sig").is_in(sample_di))
            .select(["symbol", "sig", pl.col("open").alias("exit_open")])
        )
        pair = e.join(x, on=["symbol", "sig"], how="inner")
        mkt = (
            pair.with_columns((pl.col("exit_open") / pl.col("open") - 1.0).alias("r"))
            .group_by("sig")
            .agg(pl.col("r").mean().alias(f"mkt_exec{h}"))
            .with_columns(pl.col("sig").cast(pl.Int64))
        )
        rows = rows.join(
            mkt, left_on="di", right_on="sig", how="left"
        )

    # ── 条件基线（收盘→收盘 5/20/60，与 baseline.json 同口径）──
    groups: dict[tuple[str, str, str], dict] = {}

    def add(rows_list: list[dict], dim: str) -> None:
        for r in rows_list:
            if dim == "batch" and r["stage"] not in ("bf_early", "bf_ready"):
                continue
            val = r.get(dim)
            if val is None:
                continue
            key = (r["stage"], dim, str(val))
            g = groups.setdefault(key, {
                "fwd": {h: [] for h in HORIZONS}, "exc": {h: [] for h in HORIZONS},
                "dates": set(), "waves": set(),
            })
            g["dates"].add(r["date"])
            if dim == "h2_bucket" and r.get("h2_wave"):
                g["waves"].add(r["h2_wave"])
            if dim == "batch" and r.get("batch_wave"):
                g["waves"].add(r["batch_wave"])
            for h in HORIZONS:
                f = r.get(f"fwd{h}")
                if f is not None:
                    g["fwd"][h].append(f)
                e = r.get(f"exc{h}")
                if e is not None:
                    g["exc"][h].append(e)

    record_dicts = rows.to_dicts()
    for dim in ("sse_state", "csi_state", "h2_bucket", "batch"):
        add(record_dicts, dim)

    dim_names = {"sse_state": "index_sse", "csi_state": "index_csi500", "h2_bucket": "h2", "batch": "batch"}
    conditional: dict[str, dict] = {s: {} for s in STAGES}
    for (stage, dim, val), g in groups.items():
        table = conditional[stage].setdefault(dim_names[dim], {})
        cell = {}
        for h in HORIZONS:
            cell[str(h)] = {
                "fwd": _stat(g["fwd"][h]),
                "excess": _stat(g["exc"][h]),
                "n_dates": len(g["dates"]),
                "n_waves": len(g["waves"]),
            }
        table[val] = cell

    # ── 预注册组合 ──
    combo_periods: dict[str, dict] = {}
    for key in COMBO_DESCRIPTIONS:
        sub = _combo_mask(rows, key)
        periods: dict[str, dict] = {}
        for pname, years in (
            ("all", None),
            ("2023", [2023]), ("2024", [2024]), ("2025", [2025]), ("2026", [2026]),
        ):
            p = sub if years is None else sub.filter(pl.col("year").is_in(years))
            if p.is_empty():
                periods[pname] = None
                continue
            entry_period = {
                "n": int(p.height),
                "n_dates": int(p["date"].n_unique()),
                "gross": _combo_stats(p, 0.0),
            }
            entry_period["costs"] = {
                f"{c:.3f}": {
                    "gross_median": round(float(p["exec20"].median()), 4),
                    "net_median": round(float((p["exec20"] - c).median()), 4),
                    "net_win": round(float(((p["exec20"] - c) > 0).mean()), 4),
                    "net_excess_median": round(float(((p["exec20"] - p["mkt_exec20"]) - c).median()), 4),
                    "net_excess_win": round(float((((p["exec20"] - p["mkt_exec20"]) - c) > 0).mean()), 4),
                }
                for c in COSTS
            }
            periods[pname] = entry_period
        combo_periods[key] = {"description": COMBO_DESCRIPTIONS[key], "periods": periods}

    def _subset_stats(key: str, years: list[int] | None, cost: float) -> dict | None:
        sub = _combo_mask(rows, key)
        if years is not None:
            sub = sub.filter(pl.col("year").is_in(years))
        return _combo_stats(sub, cost)

    folds = [
        {"name": "2025", "train": [2024], "test": [2025]},
        {"name": "2026", "train": [2024, 2025], "test": [2026]},
    ]
    wf_folds: list[dict] = []
    all_passed = True
    for fold in folds:
        eligible = []
        for key in COMBO_DESCRIPTIONS:
            st = _subset_stats(key, fold["train"], BASE_COST)
            if st and st["n"] >= MIN_TRAIN_N and st["n_dates"] >= MIN_TRAIN_DATES:
                eligible.append((st["net_excess_median"], st["n"], key, st))
        eligible.sort(key=lambda x: (-x[0], -x[1], x[2]))
        if not eligible:
            wf_folds.append({
                "name": fold["name"], "selected": None, "reason": "无满足训练门槛的组合",
                "train": None, "test": None, "passed": False,
            })
            all_passed = False
            continue
        _, _, pick, train_stat = eligible[0]
        test_stat = _subset_stats(pick, fold["test"], BASE_COST)
        test_03 = _subset_stats(pick, fold["test"], 0.0030)
        reasons = []
        if test_stat is None or test_stat["n"] < MIN_TEST_N:
            reasons.append("测试样本 n<200")
        if test_stat is None or test_stat["n_dates"] < MIN_TEST_DATES:
            reasons.append("测试不同信号日 <10")
        if test_stat is None or not (test_stat["net_excess_median"] > 0):
            reasons.append("base cost 净超额中位 ≤0")
        if test_stat is None or not (test_stat["net_win"] > 0.5):
            reasons.append("净收益胜率 ≤50%")
        if test_03 is None or not (test_03["net_excess_median"] > 0):
            reasons.append("cost 0.30% 净超额中位 ≤0")
        passed = not reasons
        all_passed = all_passed and passed
        wf_folds.append({
            "name": fold["name"], "selected": pick,
            "description": COMBO_DESCRIPTIONS[pick],
            "train": train_stat, "test": test_stat, "test_cost_030": test_03,
            "passed": passed, "reasons": reasons,
        })

    result = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "window": {
            "start": str(all_dates[0]), "end": str(all_dates[-1]),
            "sample_every": sample_every, "theta": THRESHOLD,
            "h2_horizon_calendar_days": H2_HORIZON_DAYS,
            "h2_active_age_td": H2_ACTIVE_AGE_TD,
            "base_cost": BASE_COST, "costs": list(COSTS),
            "symbols_st_skipped": skipped_st,
            "elapsed_s": round(time.time() - t0, 1),
        },
        "definitions": {
            "index_sse": INDEX_SYMBOLS["sse"], "index_csi500": INDEX_SYMBOLS["csi500"],
            "h2_labels": {"low_revert": "<=15%", "high_revert": ">=57%", "mid": "15-57%"},
            "h2_bucket": "最近已完成20自然日窗的波：kind；age<=30交易日；否则 stale；无完成波 none",
            "batch": "early=波首-2~+3自然日转入底部形成；late=+3~+20；other；downtrend=na；early 优先",
            "cost": "往返：佣金0.05% + 卖出印花税0.05% + 滑点0.10% = 0.20%（敏感 0.10/0.30%）",
            "execution": "t+1 开盘买 → t+1+20 开盘卖；市场=同日同法全样本等权",
            "prereg": "docs/low-position-prereg-20261217.md",
        },
        "conditional": conditional,
        "combos": combo_periods,
        "walk_forward": wf_folds,
        "decision": {
            "passed": bool(all_passed),
            "rule": "两个测试折：n>=200、dates>=10、base cost 净超额中位>0、净收益胜率>50%、cost 0.30% 净超额中位>0",
            "conclusion": "通过，可进入策略/监控候选" if all_passed else "未通过：不接策略/监控，只保留观察池与条件基线",
        },
        "caveat": (
            "每5交易日抽样、样本高度重叠；walk-forward 只有2折；H2只有15波且分布不均；"
            "ST过滤基于当前简称（历史ST不可得）；成本为估计值。描述性/方向性证据，非显著性结论。"
        ),
    }
    return result


def _write(data_dir: Path, payload: dict) -> Path:
    folder = data_dir / "low_position"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "conditional.json"
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    tmp.replace(target)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="低位潜伏 · 条件基线 + 预注册筛选")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--sample-every", type=int, default=SAMPLE_EVERY)
    args = parser.parse_args()
    payload = run_conditional(args.data_dir, sample_every=max(1, args.sample_every))
    if payload.get("error"):
        raise SystemExit(payload["error"])
    target = _write(args.data_dir, payload)
    print(f"写入 {target}  elapsed={payload['window']['elapsed_s']}s")
    for key, c in payload["combos"].items():
        p = c["periods"].get("2026")
        if p:
            base = p["costs"]["0.002"]
            print(
                f"{key:16s} 2026 n={p['n']:5d} dates={p['n_dates']:3d} "
                f"net_med={base['net_median']:+.2%} net_excess={base['net_excess_median']:+.2%} "
                f"net_win={base['net_win']:.1%}"
            )
    for f in payload["walk_forward"]:
        print("fold", f["name"], "selected=", f["selected"], "passed=", f["passed"], f.get("reasons"))
        if f.get("test"):
            t = f["test"]
            print("   test n=", t["n"], "net_excess=", t["net_excess_median"], "net_win=", t["net_win"])
    print("decision:", payload["decision"])


if __name__ == "__main__":
    main()
