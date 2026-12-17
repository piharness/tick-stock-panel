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

from app.services.low_position_value import (  # noqa: E402
    MIN_INDUSTRY,
    QUALITY_CUT,
    VALUE_CUT,
    add_features,
    attach_reference,
    build_snapshot,
    load_industry_map,
    load_names,
    load_shares,
    load_signal_meta,
    load_st_days,
    load_statements,
)
from app.services.market_lifecycle import Lifecycle  # noqa: E402
from app.services.stock_state import _seg_key  # noqa: E402
from scripts.low_position_baseline import SAMPLE_EVERY, _gap  # noqa: E402

DEFAULT_DATA_DIR = _REPO_ROOT / "data"
STAGES = ("dt_ready", "bf_early", "bf_ready")
WINDOW_START = date(2023, 10, 9)
HISTORY_START = "2021-01"
HORIZONS = (20, 60, 120)
PRIMARY_H = 60
BASE_COST = 0.0020
COSTS = (0.0010, 0.0020, 0.0030)

BOOT_BLOCK = 12  # 12 个样本日 = 60 个交易日
BOOT_REPS = 1000
BOOT_SEED = 20261217
BOOTSTRAP_ARMS = (
    ("pooled_low", "QV"),
    ("bf_early", "QV"),
    ("pooled_low", "core_V"),
    ("all_market", "QV"),
)


# ── 数据加载 ─────────────────────────────────────────────────────────────


def _load_prices(data_dir: Path, history_start: str = HISTORY_START) -> pl.DataFrame:
    """复权开/收盘（adj_factor 累计）+ 250 日回撤，供预热、状态与执行收益。"""
    dirs = sorted(
        d for d in (data_dir / "kline_daily").glob("date=*")
        if d.name.split("=", 1)[1] >= history_start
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


# ── 历史面板与执行收益 ───────────────────────────────────────────────────


def _build_history(
    data_dir: Path,
    sample_every: int,
    history_start: str = HISTORY_START,
    window_start: date = WINDOW_START,
    window_end: date | None = None,
    min_year: int = 2021,
) -> pl.DataFrame:
    k = _load_prices(data_dir, history_start)
    all_dates: list[date] = sorted(k["date"].unique().to_list())
    window_dates = [
        d for d in all_dates
        if d >= window_start and (window_end is None or d <= window_end)
    ]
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

    meta = load_signal_meta(data_dir, sample_dates)
    names = load_names(data_dir)
    fund, annual = load_statements(data_dir, min_year=min_year)
    shares = load_shares(data_dir)
    st_days = load_st_days(data_dir)
    panel = attach_reference(panel, fund, annual, shares, names, st_days)

    # 行业映射（当前一级；缺失回退由 _load_industry_map 处理）
    ind_map = load_industry_map(data_dir)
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
    panel = add_features(panel)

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
    out["window"]["start"] = str(panel["date"].min())
    out["window"]["end"] = str(panel["date"].max())
    out["window"]["n_rows"] = int(panel.height)
    out["window"]["n_dates"] = int(panel["date"].n_unique())
    out["snapshot"] = build_snapshot(data_dir)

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
