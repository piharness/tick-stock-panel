"""底部形成 ETF 短交易的筛选条件复核：跌 1~2% + 高波 + 持续缩量，尾盘买。

用户 2026-12-28 的新规则：
  底部形成 + 高波（20 日波动的 500 日分位 >66%）
  + 全市场成交额 20 日均额连续 5 个交易日下降
  + 当日跌幅大于 1%、小于 2%
  + 尾盘买入（日线收盘近似）
  配 +2% 止盈 / -2% 止损 / 3 日时间退出。

这里先把「底部形成」的 ETF-日全部铺成一张基础面板，再在面板上切不同的
筛选条件；这样任何条件组合都共用同一份五态、回撤、波动、退出模拟。
旧规则（回撤 -50~-35%、涨跌 ±1%、20/60 <=0.90）用来做回归校验：
必须复现 623 笔 / -55.0bp 的旧结果，否则说明面板口径漂了。
"""

from __future__ import annotations

import argparse
import json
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
OUT = DATA / ".scratch" / "etf_bottom_quick_trade_v2_20261228.json"
PANEL_OUT = DATA / ".scratch" / "etf_bottom_base_panel_20261228.parquet"
GRID_OUT = DATA / ".scratch" / "etf_bottom_filter_grid_20261228.parquet"


def _market(asof: str) -> pd.DataFrame:
    reg = (
        pd.read_parquet(DATA / "regime_history" / "part.parquet", columns=["date", "total_amount"])
        .assign(date=lambda d: d["date"].astype(str).str[:10])
        .dropna(subset=["total_amount"])
        .sort_values("date")
    )
    for n in (5, 10, 20, 60):
        reg[f"a{n}"] = reg["total_amount"].rolling(n, min_periods=n).mean()
    reg["mkt_ratio"] = reg["a20"] / reg["a60"]
    down = (reg["a20"].diff() < 0).fillna(False)
    streak: list[int] = []
    run = 0
    for flag in down:
        run = run + 1 if flag else 0
        streak.append(run)
    reg["a20_down_streak"] = streak
    reg["mkt_shrink5"] = reg["a20_down_streak"] >= 5
    reg["mkt_shrink10"] = reg["a20_down_streak"] >= 10
    reg["mkt_ratio90"] = reg["mkt_ratio"] <= 0.90
    reg["mkt_ratio100"] = reg["mkt_ratio"] <= 1.0
    reg["mkt_term"] = (
        (reg["a5"] < reg["a10"]) & (reg["a10"] < reg["a20"]) & (reg["a20"] < reg["a60"])
    ).fillna(False)
    return reg[reg["date"] <= asof].copy()


def build_panel(asof: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    adj_all = B.load_adjusted(DATA)
    adj = adj_all.filter(pl.col("date") <= asof)
    meta = B.EL._classify()
    adj = (
        adj.join(meta, on="symbol", how="inner")
        .filter(~pl.col("symbol").is_in(list(B.COMMODITY_FUTURES)))
        .filter((pl.col("close") > 0) & (pl.col("volume") > 0))
        .unique(subset=["symbol", "date"], keep="last")
        .sort(["symbol", "date"])
    )
    reg = _market(asof)
    ratio_map = dict(zip(reg["date"], reg["mkt_ratio"], strict=True))
    shrink5_map = dict(zip(reg["date"], reg["mkt_shrink5"], strict=True))
    rows: list[pd.DataFrame] = []
    for key, pl_sub in adj.group_by("symbol", maintain_order=True):
        sym = key[0] if isinstance(key, tuple) else key
        pl_sub = pl_sub.sort("date")
        if pl_sub.height < B.BAR_MIN:
            continue
        try:
            lc = B.Lifecycle(
                sym, pl_sub.select(["date", "close", "volume"]), B.DEFAULT_THRESHOLD, with_stats=False
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] {sym} Lifecycle 失败：{exc}")
            continue
        s = pl_sub.to_pandas()
        st = pd.Series([p.state for p in lc.points], index=lc.dates)
        s["state"] = s["date"].map(st)
        s["ret"] = s["close"].pct_change()
        s["hi250"] = s["close"].rolling(250, min_periods=200).max()
        s["dd"] = s["close"] / s["hi250"] - 1
        s["vol20"] = s["ret"].rolling(20, min_periods=15).std()
        s["volpct"] = s["vol20"].rolling(500, min_periods=250).rank(pct=True)
        s["mkt_ratio"] = s["date"].map(ratio_map)
        s["mkt_shrink5"] = s["date"].map(shrink5_map).fillna(False)

        bar_ok = np.arange(len(s)) >= B.BAR_MIN - 1
        pos = np.where(bar_ok & (s["state"] == "bottom_forming").to_numpy())[0]
        if len(pos) == 0:
            continue
        o = s["open"].to_numpy(float)
        h = s["high"].to_numpy(float)
        l = s["low"].to_numpy(float)
        c = s["close"].to_numpy(float)
        entry = c
        gross, why, exit_day, exit_px = B.simulate_exits(o, h, l, c, entry, 1)
        net = gross - B.COST_RT
        open_next = np.r_[o[1:], np.nan]
        gross_o, why_o, _, exit_px_o = B.simulate_exits(o, h, l, c, open_next, 2)
        net_o = gross_o - B.COST_RT

        ev = s.iloc[pos].copy()
        ev["entry_close"] = c[pos]
        ev["tp_px"] = c[pos] * (1 + B.TP)
        ev["sl_px"] = c[pos] * (1 + B.SL)
        ev["exit_px"] = exit_px[pos]
        ev["exit_reason"] = why[pos]
        ev["exit_day"] = exit_day[pos]
        ev["gross"] = gross[pos]
        ev["net"] = net[pos]
        ev["pending"] = ~np.isfinite(gross[pos])
        ex_dates = np.empty(len(pos), dtype=object)
        ex_dates[:] = None
        comp = np.isfinite(gross[pos])
        ex_dates[comp] = s["date"].to_numpy()[pos[comp] + exit_day[pos[comp]]]
        ev["exit_date"] = ex_dates
        ev["entry_next_open"] = open_next[pos]
        ev["exit_px_t1open"] = exit_px_o[pos]
        ev["exit_reason_t1open"] = why_o[pos]
        ev["gross_t1open"] = gross_o[pos]
        ev["net_t1open"] = net_o[pos]
        ev["pending_t1open"] = ~np.isfinite(gross_o[pos])
        rows.append(ev)

    if not rows:
        raise SystemExit("底板为空：没有底部形成的 ETF-日")
    panel = pd.concat(rows, ignore_index=True)
    panel["month"] = panel["date"].str[:7]
    mkt_feats = reg[
        ["date", "a20", "a60", "a20_down_streak", "mkt_shrink10",
         "mkt_ratio90", "mkt_ratio100", "mkt_term"]
    ].rename(columns={
        "a20": "mkt_a20", "a60": "mkt_a60", "a20_down_streak": "mkt_a20_down_streak",
    })
    panel = panel.merge(mkt_feats, on="date", how="left")
    return panel, reg


def stats(panel: pd.DataFrame, mask: pd.Series) -> dict:
    x = panel[mask]
    completed = x[x["net"].notna()]
    out = B._month_stats(completed)
    out["n_signals"] = len(x)
    out["pending"] = int(x["net"].isna().sum())
    out["first_signal"] = str(x["date"].min()) if len(x) else None
    out["last_signal"] = str(x["date"].max()) if len(x) else None
    if len(completed):
        by_year = (
            completed.assign(year=completed["date"].str[:4])
            .groupby("year")
            .agg(
                n=("net", "size"),
                mean_bp=("net", lambda s: round(float(s.mean() * 1e4), 1)),
                win=("net", lambda s: round(float((s > 0).mean()), 3)),
                t1_mean=("net_t1open", lambda s: (
                    round(float(s.mean() * 1e4), 1) if s.notna().any() else None
                )),
            )
        )
        out["yearly"] = json.loads(by_year.reset_index().to_json(orient="records", force_ascii=False))
    if len(completed):
        out["exit_reason"] = {
            k: {"n": len(v), "mean_bp": round(float(v["net"].mean()) * 1e4, 1)}
            for k, v in completed.groupby("exit_reason")
        }
    if len(completed):
        alt = completed[completed["net_t1open"].notna()]
        out["t1open"] = B._month_stats(alt, "net_t1open", "date", "gross_t1open")
    return out


def _month_t(sub: pd.DataFrame) -> tuple[float | None, float | None]:
    if not len(sub):
        return None, None
    m = sub.groupby("month")["net"].mean()
    se = m.std(ddof=1) / np.sqrt(len(m)) if len(m) > 1 else np.nan
    t = float(m.mean() / se) if se and np.isfinite(se) and se > 0 else None
    return round(float(m.mean() * 1e4), 1), (round(t, 2) if t is not None else None)


def grid(panel: pd.DataFrame) -> pd.DataFrame:
    markets = {
        "shrink5": panel["mkt_shrink5"].fillna(False).astype(bool),
        "shrink10": panel["mkt_shrink10"].fillna(False).astype(bool),
        "ratio90": panel["mkt_ratio90"].fillna(False).astype(bool),
        "ratio100": panel["mkt_ratio100"].fillna(False).astype(bool),
        "term": panel["mkt_term"].fillna(False).astype(bool),
        "none": pd.Series(True, index=panel.index),
    }
    vols = {"none": None, "0.66": 0.66, "0.75": 0.75, "0.85": 0.85}
    dds = {
        "none": None,
        "old_-50_-35": (-0.50, -0.35),
        "-60_-40": (-0.60, -0.40),
        "-45_-30": (-0.45, -0.30),
        "-40_-20": (-0.40, -0.20),
    }
    rets = {
        "proposed_-2_-1": (-0.02, -0.01),
        "-3_-1": (-0.03, -0.01),
        "-2_0": (-0.02, 0.0),
        "-3_0": (-0.03, 0.0),
        "-1_0": (-0.01, 0.0),
        "-3_-2": (-0.03, -0.02),
        "-5_-3": (-0.05, -0.03),
        "-1_1": (-0.01, 0.01),
        "none": None,
    }
    rows: list[dict] = []
    for market_name, market_mask in markets.items():
        for vol_name, vol_thr in vols.items():
            vm = market_mask if vol_thr is None else market_mask & (panel["volpct"] > vol_thr)
            for dd_name, dd in dds.items():
                dm = vm if dd is None else vm & (panel["dd"] > dd[0]) & (panel["dd"] <= dd[1])
                for ret_name, rg in rets.items():
                    rm = dm if rg is None else dm & (panel["ret"] > rg[0]) & (panel["ret"] < rg[1])
                    x = panel[rm]
                    c = x[x["net"].notna()]
                    tr = c[c["date"] < "2023-01-01"]
                    te = c[c["date"] >= "2023-01-01"]
                    tr_month, tr_t = _month_t(tr)
                    te_month, te_t = _month_t(te)
                    t1 = c[c["net_t1open"].notna()]
                    t1x = t1[["month"]].copy()
                    t1x["net"] = t1["net_t1open"].to_numpy()
                    t1_month, t1_t = _month_t(t1x)
                    rows.append({
                        "market": market_name, "vol": vol_name, "dd": dd_name, "ret": ret_name,
                        "n": len(c), "train_n": len(tr), "test_n": len(te),
                        "mean_bp": round(float(c["net"].mean() * 1e4), 1) if len(c) else None,
                        "win": round(float((c["net"] > 0).mean()), 3) if len(c) else None,
                        "train_mean": round(float(tr["net"].mean() * 1e4), 1) if len(tr) else None,
                        "test_mean": round(float(te["net"].mean() * 1e4), 1) if len(te) else None,
                        "train_month": tr_month, "train_t": tr_t,
                        "test_month": te_month, "test_t": te_t,
                        "t1_mean": round(float(t1["net_t1open"].mean() * 1e4), 1) if len(t1) else None,
                        "t1_month": t1_month, "t1_t": t1_t,
                    })
    return pd.DataFrame(rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", default="2026-12-28")
    args = ap.parse_args()
    asof = args.asof
    panel, reg = build_panel(asof)
    panel.to_parquet(PANEL_OUT, index=False)

    old = (
        (panel["mkt_ratio"] <= 0.90)
        & (panel["volpct"] > B.VOL_HI)
        & (panel["dd"] <= B.LOW)
        & (panel["dd"] > B.DEEP)
        & (panel["ret"].abs() <= B.CHG_LIMIT)
    )
    old_stats = stats(panel, old)
    if old_stats.get("n") != 623 or abs(old_stats.get("mean_bp", 0) + 55.0) > 0.2:
        raise SystemExit(f"旧规则回归失败：{old_stats}")

    proposed = (
        panel["mkt_shrink5"].fillna(False).astype(bool)
        & (panel["volpct"] > B.VOL_HI)
        & (panel["ret"] > -0.02)
        & (panel["ret"] < -0.01)
    )
    proposed_stats = stats(panel, proposed)
    candidate = (
        panel["mkt_shrink5"].fillna(False).astype(bool)
        & (panel["volpct"] > B.VOL_HI)
        & (panel["dd"] <= B.LOW)
        & (panel["dd"] > B.DEEP)
        & (panel["ret"] > -0.03)
        & (panel["ret"] < -0.01)
    )
    candidate_stats = stats(panel, candidate)
    grid_df = grid(panel)
    grid_df.to_parquet(GRID_OUT, index=False)
    valid = grid_df[
        (grid_df["n"] >= 50) & (grid_df["train_n"] >= 20) & (grid_df["test_n"] >= 20)
    ].copy()
    valid["min_mean"] = valid[["train_mean", "test_mean"]].min(axis=1)
    both = valid[valid["train_mean"] > 0].copy()
    both = both[both["test_mean"] > 0].sort_values("min_mean", ascending=False)
    top_cols = [
        "market", "vol", "dd", "ret", "n", "train_n", "test_n", "mean_bp", "win",
        "train_mean", "test_mean", "train_month", "train_t", "test_month", "test_t",
        "t1_mean", "t1_month", "t1_t",
    ]

    cur = panel[panel["date"] == asof].copy()
    latest_p = DATA / "etf_lifecycle" / "latest.json"
    if latest_p.exists():
        latest_symbols = {
            x["symbol"] for x in json.loads(latest_p.read_text(encoding="utf-8")).get("items", [])
        }
        cur["in_lifecycle_page"] = cur["symbol"].isin(latest_symbols)
    else:
        cur["in_lifecycle_page"] = False
    cur_mask = (
        (cur["volpct"] > B.VOL_HI)
        & (cur["ret"] > -0.02)
        & (cur["ret"] < -0.01)
        & cur["mkt_shrink5"].fillna(False).astype(bool)
    )
    cur_candidates = cur[cur_mask].sort_values("dd")[
        ["symbol", "name", "state", "close", "dd", "volpct", "ret",
         "mkt_ratio", "mkt_a20_down_streak", "in_lifecycle_page",
         "entry_close", "tp_px", "sl_px"]
    ]
    mkt_row = reg[reg["date"] == asof].iloc[-1]
    market_asof = {
        "ratio": float(mkt_row["mkt_ratio"]),
        "a20": float(mkt_row["a20"]),
        "a60": float(mkt_row["a60"]),
        "a20_down_streak": int(mkt_row["a20_down_streak"]),
        "shrink5": bool(mkt_row["mkt_shrink5"]),
        "term": bool(mkt_row["mkt_term"]),
    }
    current = {
        "state_bottom": len(cur),
        "high_vol": int((cur["volpct"] > B.VOL_HI).sum()),
        "drop_1_2_all": int(((cur["ret"] > -0.02) & (cur["ret"] < -0.01)).sum()),
        "high_vol_drop": int(
            ((cur["volpct"] > B.VOL_HI) & (cur["ret"] > -0.02) & (cur["ret"] < -0.01)).sum()
        ),
        "shrink5": int(cur["mkt_shrink5"].fillna(False).sum()),
        "final": len(cur_candidates),
        "candidates": json.loads(cur_candidates.to_json(orient="records", force_ascii=False)),
        "market": market_asof,
        "next_days": B._next_market_days(asof, 3),
    }
    summary = {
        "asof": asof,
        "proposed_rule": {
            "state": "bottom_forming",
            "vol": f"volpct > {B.VOL_HI}",
            "market": "20日均额连续5个交易日下降",
            "ret": "(-2%, -1%) 不含边界",
            "entry": "T日收盘（尾盘）；另给T+1开盘",
            "exit": "+2% / -2% / 第3日收盘",
        },
        "panel_rows": len(panel),
        "old_rule_verification": old_stats,
        "proposed": proposed_stats,
        "candidate_forward": candidate_stats,
        "grid": {
            "combos": len(grid_df),
            "valid": len(valid),
            "both_positive": len(both),
            "both_positive_shrink5": len(both[both["market"] == "shrink5"]),
            "top_both_positive": json.loads(both.head(10)[top_cols].to_json(orient="records", force_ascii=False)),
            "top_shrink5_both_positive": json.loads(
                both[both["market"] == "shrink5"].head(10)[top_cols].to_json(
                    orient="records", force_ascii=False
                )
            ),
            "note": "exploratory grid; train < 2023-01-01, test >= 2023-01-01; no FDR",
        },
        "current": current,
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    print(f"\n写出 {PANEL_OUT} / {OUT}")


if __name__ == "__main__":
    main()
