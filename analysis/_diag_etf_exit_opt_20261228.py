"""退出结构优化：固定「底部形成 + 高波 + 持续缩量 + 跌 1~2%」的入场，
只改止盈/止损、时间盒、趋势退出，看能否把 ±2% / 3 日的负期望拉正。

入场沿用 v2 报告的主口径：
  bottom_forming + volpct>66% + 全市场20日均额连续5日下降
  + 当日涨跌在 (-2%, -1%)  + T 日收盘买入
并同时跑 T+1 开盘买入的无前视对照。

退出的三个维度：
  - 止盈/止损：none / 1% / 1.5% / 2% / 3% / 5%（止损对称取负）
  - 时间盒：1 / 2 / 3 / 5 / 10 / 20 个持有日
  - 趋势退出：none / 收盘跌破 MA5 / MA10 / MA20（当天收盘卖）

先在 1,266 个新规则信号上复算 v2 的基线（T 收盘 2%/-2%/3 日），
必须逐笔复现 v2 的 net，否则说明路径或退出模拟漂了。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analysis"))
sys.path.insert(0, str(ROOT / "backend"))
os.chdir(ROOT)

import _diag_etf_bottom_quick_trade_20261228 as B

DATA = ROOT / "data"
PANEL = DATA / ".scratch" / "etf_bottom_base_panel_20261228.parquet"
PATH_OUT = DATA / ".scratch" / "etf_bottom_exit_paths_20261228.parquet"
OUT = DATA / ".scratch" / "etf_exit_opt_20261228.json"
GRID_OUT = DATA / ".scratch" / "etf_exit_opt_grid_20261228.parquet"
MAX_DAYS = 21
COST = B.COST_RT
TP_GRID = [None, 0.01, 0.015, 0.02, 0.03, 0.05]
SL_GRID = [None, -0.01, -0.015, -0.02, -0.03, -0.05]
TIME_GRID = [1, 2, 3, 5, 10, 20]
TREND_GRID = [None, "ma5", "ma10", "ma20"]


def _load_panel(asof: str) -> pd.DataFrame:
    if not PANEL.exists():
        raise SystemExit(f"缺少 {PANEL}；先运行 analysis/_diag_etf_bottom_quick_trade_v2_20261228.py")
    panel = pd.read_parquet(PANEL)
    if str(panel["date"].max()) != asof:
        raise SystemExit(
            f"基础面板最后一天 {panel['date'].max()} != --asof {asof}；先重建面板"
        )
    return panel


def _events(panel: pd.DataFrame) -> pd.DataFrame:
    proposed = (
        panel["mkt_shrink5"].fillna(False).astype(bool)
        & (panel["volpct"] > B.VOL_HI)
        & (panel["ret"] > -0.02)
        & (panel["ret"] < -0.01)
    )
    candidate = (
        panel["mkt_shrink5"].fillna(False).astype(bool)
        & (panel["volpct"] > B.VOL_HI)
        & (panel["dd"] <= B.LOW)
        & (panel["dd"] > B.DEEP)
        & (panel["ret"] > -0.03)
        & (panel["ret"] < -0.01)
    )
    events = panel[proposed | candidate].copy()
    events["in_proposed"] = proposed.reindex(events.index).to_numpy()
    events["in_candidate"] = candidate.reindex(events.index).to_numpy()
    events = events.reset_index(drop=True)
    events["event_id"] = np.arange(len(events))
    events["month"] = events["date"].str[:7]
    return events


def _paths(events: pd.DataFrame, asof: str) -> tuple[pd.DataFrame, dict[str, np.ndarray]]:
    adj = B.load_adjusted(DATA).filter(pl.col("date") <= asof)
    adj = (
        adj.filter(pl.col("symbol").is_in(events["symbol"].unique().tolist()))
        .filter((pl.col("close") > 0) & (pl.col("volume") > 0))
        .unique(subset=["symbol", "date"], keep="last")
        .sort(["symbol", "date"])
    )
    d = adj.to_pandas()
    d = d.sort_values(["symbol", "date"]).reset_index(drop=True)
    for n in (5, 10, 20):
        d[f"ma{n}"] = d.groupby("symbol", sort=False)["close"].transform(
            lambda s, n=n: s.rolling(n, min_periods=n).mean()
        )
    by_sym = {s: g.reset_index(drop=True) for s, g in d.groupby("symbol", sort=False)}
    date_pos = {s: {x: i for i, x in enumerate(g["date"])} for s, g in by_sym.items()}
    rows: list[dict] = []
    for ev in events.itertuples(index=False):
        g = by_sym.get(ev.symbol)
        i = date_pos.get(ev.symbol, {}).get(ev.date)
        if g is None or i is None:
            continue
        fut = g.iloc[i + 1 : i + 1 + MAX_DAYS]
        for k, r in enumerate(fut.itertuples(index=False), start=1):
            rows.append({
                "event_id": int(ev.event_id),
                "k": k,
                "date": r.date,
                "open": r.open,
                "high": r.high,
                "low": r.low,
                "close": r.close,
                "ma5": r.ma5,
                "ma10": r.ma10,
                "ma20": r.ma20,
            })
    path = pd.DataFrame(rows)
    path.to_parquet(PATH_OUT, index=False)
    fields = ["open", "high", "low", "close", "ma5", "ma10", "ma20"]
    arrs = {f: np.full((len(events), MAX_DAYS), np.nan) for f in fields}
    if len(path):
        eid = path["event_id"].to_numpy(int)
        k = path["k"].to_numpy(int) - 1
        for f in fields:
            arrs[f][eid, k] = path[f].to_numpy(float)
    return path, arrs


def _simulate(
    events: pd.DataFrame,
    arrs: dict[str, np.ndarray],
    entry_kind: str,
    tp: float | None,
    sl: float | None,
    time_box: int,
    trend: str | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """返回 (净收益, 原因, 退出相对信号日的 k)。"""
    n = len(events)
    o, h, low, c = arrs["open"], arrs["high"], arrs["low"], arrs["close"]
    if entry_kind == "close":
        entry = events["entry_close"].to_numpy(float)
        start = 0
    else:
        entry = o[:, 0].copy()
        start = 1
    exit_px = np.full(n, np.nan)
    reason = np.empty(n, dtype=object)
    reason[:] = ""
    exit_day = np.full(n, -1, dtype=int)
    tpx = entry * (1 + tp) if tp is not None else np.full(n, np.nan)
    slx = entry * (1 + sl) if sl is not None else np.full(n, np.nan)
    ma = arrs[trend] if trend else None
    end = min(MAX_DAYS, start + time_box)
    for d in range(start, end):
        active = np.isfinite(entry) & ~np.isfinite(exit_px)
        ok = active & np.isfinite(o[:, d]) & np.isfinite(h[:, d]) & np.isfinite(low[:, d]) & np.isfinite(c[:, d])
        gap_tp = np.zeros(n, dtype=bool)
        gap_sl = np.zeros(n, dtype=bool)
        tie = np.zeros(n, dtype=bool)
        hit_sl = np.zeros(n, dtype=bool)
        hit_tp = np.zeros(n, dtype=bool)
        if tp is not None:
            gap_tp = ok & (o[:, d] >= tpx)
        if sl is not None:
            gap_sl = ok & (o[:, d] <= slx)
        inside = ok & ~gap_tp & ~gap_sl
        if tp is not None and sl is not None:
            tie = inside & (h[:, d] >= tpx) & (low[:, d] <= slx)
        if sl is not None:
            hit_sl = inside & ~tie & (low[:, d] <= slx)
        if tp is not None:
            hit_tp = inside & ~tie & ~hit_sl & (h[:, d] >= tpx)
        after_threshold = inside & ~tie & ~hit_sl & ~hit_tp
        trend_hit = np.zeros(n, dtype=bool)
        if ma is not None:
            trend_hit = after_threshold & np.isfinite(ma[:, d]) & (c[:, d] < ma[:, d])
        is_time = after_threshold & ~trend_hit & (d - start + 1 == time_box)
        for mask, px, why in (
            (gap_tp, o[:, d], "tp_gap"),
            (gap_sl, o[:, d], "sl_gap"),
            (tie, slx, "sl_tie"),
            (hit_sl, slx, "sl"),
            (hit_tp, tpx, "tp"),
            (trend_hit, c[:, d], "trend"),
            (is_time, c[:, d], "time"),
        ):
            exit_px[mask] = px[mask]
            reason[mask] = why
            exit_day[mask] = d
    gross = exit_px / entry - 1
    return gross - COST, reason, exit_day


def _self_test() -> None:
    """锁住两个边界：T+1 开盘 + 20 日时间盒必须用到第 21 根路径；跳空止盈。"""
    days = MAX_DAYS
    flat = np.full((1, days), 100.0)
    arrs = {
        "open": flat.copy(), "high": flat.copy(), "low": flat.copy(), "close": flat.copy(),
        "ma5": flat.copy(), "ma10": flat.copy(), "ma20": flat.copy(),
    }
    events = pd.DataFrame({"entry_close": [100.0]})
    net, reason, exit_day = _simulate(events, arrs, "next_open", None, None, 20, None)
    assert np.isfinite(net[0]) and reason[0] == "time" and exit_day[0] == 20, (net, reason, exit_day)
    net, reason, exit_day = _simulate(events, arrs, "close", 0.02, -0.02, 3, None)
    assert np.isfinite(net[0]) and reason[0] == "time" and exit_day[0] == 2, (net, reason, exit_day)
    gap = flat.copy()
    gap[0, 0] = 103.0
    arrs_gap = dict(arrs)
    arrs_gap["open"] = gap
    arrs_gap["high"] = gap
    net, reason, exit_day = _simulate(events, arrs_gap, "close", 0.02, -0.02, 3, None)
    assert reason[0] == "tp_gap" and exit_day[0] == 0, (net, reason, exit_day)
    print("self-test OK: T+1 time box 20 / T close time box 3 / gap TP")


def _month_t(net: np.ndarray, month_idx: np.ndarray, n_months: int) -> tuple[float | None, float | None]:
    ok = np.isfinite(net)
    if not ok.any():
        return None, None
    sums = np.bincount(month_idx[ok], weights=net[ok], minlength=n_months)
    counts = np.bincount(month_idx[ok], minlength=n_months)
    means = sums[counts > 0] / counts[counts > 0]
    if len(means) < 2:
        return (round(float(means.mean() * 1e4), 1), None) if len(means) else (None, None)
    se = means.std(ddof=1) / math.sqrt(len(means))
    return (
        round(float(means.mean() * 1e4), 1),
        round(float(means.mean() / se), 2) if se > 0 else None,
    )


def _stats(
    net: np.ndarray,
    events: pd.DataFrame,
    subset: np.ndarray,
    month_idx: np.ndarray,
    n_months: int,
) -> dict:
    x = net[subset]
    ok = np.isfinite(x)
    if not ok.any():
        return {"n": 0}
    dates = events.loc[subset, "date"].to_numpy()
    tr = dates < "2023-01-01"
    te = dates >= "2023-01-01"
    comp = ok
    mt, mt_t = _month_t(x, month_idx[subset], n_months)
    tr_mt, tr_t = _month_t(x[tr], month_idx[subset][tr], n_months)
    te_mt, te_t = _month_t(x[te], month_idx[subset][te], n_months)
    v = x[comp]
    if int((tr & comp).sum()) + int((te & comp).sum()) != int(comp.sum()):
        raise AssertionError("train/test completed counts do not sum to total")
    return {
        "n": int(comp.sum()),
        "pending": int((~comp).sum()),
        "mean_bp": round(float(v.mean() * 1e4), 1),
        "median_bp": round(float(np.median(v) * 1e4), 1),
        "win": round(float((v > 0).mean()), 3),
        "p1_bp": round(float(np.percentile(v, 1) * 1e4), 1),
        "p10_bp": round(float(np.percentile(v, 10) * 1e4), 1),
        "worst_bp": round(float(v.min() * 1e4), 1),
        "month_bp": mt,
        "month_t": mt_t,
        "train_n": int((tr & comp).sum()),
        "train_mean_bp": round(float(x[tr & comp].mean() * 1e4), 1) if (tr & comp).any() else None,
        "train_month_bp": tr_mt,
        "train_month_t": tr_t,
        "test_n": int((te & comp).sum()),
        "test_mean_bp": round(float(x[te & comp].mean() * 1e4), 1) if (te & comp).any() else None,
        "test_month_bp": te_mt,
        "test_month_t": te_t,
    }


def _yearly(net: np.ndarray, events: pd.DataFrame, subset: np.ndarray) -> list[dict]:
    dates = events.loc[subset, "date"].to_numpy()
    x = net[subset]
    ok = np.isfinite(x)
    if not ok.any():
        return []
    df = pd.DataFrame({"year": [d[:4] for d in dates[ok]], "net": x[ok]})
    g = df.groupby("year").agg(
        n=("net", "size"),
        mean_bp=("net", lambda s: round(float(s.mean() * 1e4), 1)),
        win=("net", lambda s: round(float((s > 0).mean()), 3)),
    )
    return json.loads(g.reset_index().to_json(orient="records", force_ascii=False))


def _gap_stats(events: pd.DataFrame, subset: np.ndarray) -> dict:
    x = events.loc[subset]
    gap = (x["entry_next_open"] / x["entry_close"] - 1).replace(
        [np.inf, -np.inf], np.nan
    ).dropna()
    if len(gap) == 0:
        return {"n": 0}
    return {
        "n": len(gap),
        "mean_bp": round(float(gap.mean() * 1e4), 1),
        "median_bp": round(float(np.median(gap) * 1e4), 1),
        "next_open_lower_pct": round(float((gap < 0).mean() * 100), 1),
        "next_open_higher_pct": round(float((gap > 0).mean() * 100), 1),
    }


def _entry_compare(grid: pd.DataFrame, signal_set: str) -> dict:
    keys = ["tp", "sl", "time_box", "trend"]
    a = grid[(grid["signal_set"] == signal_set) & (grid["entry"] == "close")].set_index(keys)
    b = grid[(grid["signal_set"] == signal_set) & (grid["entry"] == "next_open")].set_index(keys)
    cols = ["mean_bp", "month_bp", "month_t", "n"]
    j = a[cols].join(b[cols], lsuffix="_close", rsuffix="_t1", how="inner")
    j["diff_mean"] = j["mean_bp_t1"] - j["mean_bp_close"]
    j["diff_month"] = j["month_bp_t1"] - j["month_bp_close"]
    return {
        "structures": len(j),
        "per_trade_t1_better": int((j["diff_mean"] > 0).sum()),
        "per_trade_close_better": int((j["diff_mean"] < 0).sum()),
        "per_trade_median_diff_bp": round(float(j["diff_mean"].median()), 1),
        "monthly_t1_better": int((j["diff_month"] > 0).sum()),
        "monthly_close_better": int((j["diff_month"] < 0).sum()),
        "monthly_median_diff_bp": round(float(j["diff_month"].median()), 1),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", default="2026-12-28")
    args = ap.parse_args()
    asof = args.asof
    _self_test()
    panel = _load_panel(asof)
    events = _events(panel)
    path, arrs = _paths(events, asof)
    months = sorted(events["month"].unique())
    month_map = {m: i for i, m in enumerate(months)}
    month_idx = events["month"].map(month_map).to_numpy(int)
    proposed_mask = events["in_proposed"].to_numpy(bool)
    candidate_mask = events["in_candidate"].to_numpy(bool)

    # 先逐笔复现 v2 的基线：T 收盘 2%/-2%/3 日 与 T+1 开盘。
    base_net, _, _ = _simulate(events, arrs, "close", 0.02, -0.02, 3, None)
    base_t1, _, _ = _simulate(events, arrs, "next_open", 0.02, -0.02, 3, None)
    panel_net = events["net"].to_numpy(float)
    panel_t1 = events["net_t1open"].to_numpy(float)
    ok_net = np.isfinite(panel_net) & np.isfinite(base_net)
    ok_t1 = np.isfinite(panel_t1) & np.isfinite(base_t1)
    if abs(panel_net[ok_net] - base_net[ok_net]).max() > 1e-10:
        raise SystemExit("T 日收盘基线没有逐笔复现 v2 的 net")
    if abs(panel_t1[ok_t1] - base_t1[ok_t1]).max() > 1e-10:
        raise SystemExit("T+1 开盘基线没有逐笔复现 v2 的 net_t1open")

    rows: list[dict] = []
    for entry_kind in ("close", "next_open"):
        for tp in TP_GRID:
            for sl in SL_GRID:
                for tb in TIME_GRID:
                    for trend in TREND_GRID:
                        net, _, _ = _simulate(events, arrs, entry_kind, tp, sl, tb, trend)
                        for name, subset in (("proposed", proposed_mask), ("candidate", candidate_mask)):
                            st = _stats(net, events, subset, month_idx, len(months))
                            if st.get("n", 0) == 0:
                                continue
                            rows.append({
                                "signal_set": name,
                                "entry": entry_kind,
                                "tp": "none" if tp is None else f"{tp * 100:g}%",
                                "sl": "none" if sl is None else f"{sl * 100:g}%",
                                "time_box": tb,
                                "trend": trend or "none",
                                **st,
                            })
    grid = pd.DataFrame(rows)
    grid.to_parquet(GRID_OUT, index=False)

    def top(df: pd.DataFrame, entry: str, signal_set: str) -> list[dict]:
        x = df[
            (df["entry"] == entry)
            & (df["signal_set"] == signal_set)
            & (df["n"] >= 200)
            & (df["train_n"] >= 50)
            & (df["test_n"] >= 30)
        ].copy()
        x["min_mean"] = x[["train_mean_bp", "test_mean_bp"]].min(axis=1)
        x = x.sort_values(["min_mean", "month_t"], ascending=False)
        cols = [
            "tp", "sl", "time_box", "trend", "n", "mean_bp", "win", "p10_bp",
            "p1_bp", "worst_bp", "month_bp", "month_t",
            "train_n", "train_mean_bp", "train_month_t",
            "test_n", "test_mean_bp", "test_month_t",
        ]
        return json.loads(x.head(15)[cols].to_json(orient="records", force_ascii=False))

    def top_ratio(df: pd.DataFrame, entry: str, signal_set: str) -> list[dict]:
        x = df[
            (df["entry"] == entry)
            & (df["signal_set"] == signal_set)
            & (df["n"] >= 200)
            & (df["train_n"] >= 50)
            & (df["test_n"] >= 30)
            & (df["train_mean_bp"] > 0)
            & (df["test_mean_bp"] > 0)
        ].copy()
        x["ratio"] = (x["mean_bp"] / x["p1_bp"].abs().replace(0, np.nan)).round(3)
        x = x.sort_values("ratio", ascending=False)
        cols = [
            "tp", "sl", "time_box", "trend", "n", "mean_bp", "win", "p1_bp",
            "worst_bp", "month_t", "train_mean_bp", "test_mean_bp", "ratio",
        ]
        return json.loads(x.head(10)[cols].to_json(orient="records", force_ascii=False))

    selected_defs = {
        "baseline_2_m2_3d": (0.02, -0.02, 3, None),
        "max_mean_5_nosl_20d": (0.05, None, 20, None),
        "risk_adjusted_5_m5_20d": (0.05, -0.05, 20, None),
        "winrate_2_m5_20d": (0.02, -0.05, 20, None),
        "conservative_3_m5_20d": (0.03, -0.05, 20, None),
        "trend_ma10_5_m5_20d": (0.05, -0.05, 20, "ma10"),
        "trend_ma20_5_m5_20d": (0.05, -0.05, 20, "ma20"),
        "no_tp_nosl_20d": (None, None, 20, None),
    }
    selected: dict[str, dict] = {}
    for label, (tp, sl, tb, trend) in selected_defs.items():
        selected[label] = {}
        for entry_kind in ("close", "next_open"):
            net, _, _ = _simulate(events, arrs, entry_kind, tp, sl, tb, trend)
            st = _stats(net, events, proposed_mask, month_idx, len(months))
            st["yearly"] = _yearly(net, events, proposed_mask)
            selected[label][entry_kind] = st

    summary = {
        "asof": asof,
        "rule": {
            "entry": "bottom_forming + volpct>66% + shrink5 + ret (-2%, -1%)",
            "exit_grid": {
                "tp": TP_GRID, "sl": SL_GRID, "time_box": TIME_GRID, "trend": TREND_GRID,
                "entry": ["close", "next_open"],
            },
            "cost_rt": COST,
        },
        "panel_rows": len(panel),
        "events": {
            "proposed": int(proposed_mask.sum()),
            "candidate": int(candidate_mask.sum()),
            "union": len(events),
        },
        "paths": {
            "rows": len(path),
            "max_days": MAX_DAYS,
            "last_future_date": str(path["date"].max()) if len(path) else None,
        },
        "baseline": {
            "close_2pct_3d": _stats(base_net, events, proposed_mask, month_idx, len(months)),
            "next_open_2pct_3d": _stats(base_t1, events, proposed_mask, month_idx, len(months)),
        },
        "selected": selected,
        "entry_timing": {
            "gap": {
                "proposed": _gap_stats(events, proposed_mask),
                "candidate": _gap_stats(events, candidate_mask),
            },
            "grid": {
                "proposed": _entry_compare(grid, "proposed"),
                "candidate": _entry_compare(grid, "candidate"),
            },
            "selected": {
                label: {
                    "close_mean_bp": selected[label]["close"]["mean_bp"],
                    "t1_mean_bp": selected[label]["next_open"]["mean_bp"],
                    "close_month_bp": selected[label]["close"]["month_bp"],
                    "t1_month_bp": selected[label]["next_open"]["month_bp"],
                    "close_month_t": selected[label]["close"]["month_t"],
                    "t1_month_t": selected[label]["next_open"]["month_t"],
                }
                for label in selected
            },
        },
        "grid": {
            "rows": len(grid),
            "proposed_close_top": top(grid, "close", "proposed"),
            "proposed_next_open_top": top(grid, "next_open", "proposed"),
            "candidate_next_open_top": top(grid, "next_open", "candidate"),
            "proposed_next_open_top_ratio": top_ratio(grid, "next_open", "proposed"),
        },
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    print(f"\n写出 {PATH_OUT} / {OUT} / {GRID_OUT}")


if __name__ == "__main__":
    main()
