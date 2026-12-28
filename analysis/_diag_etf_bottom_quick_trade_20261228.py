"""底部形成 ETF 的短交易验证：跌 35~50% × 高波分位 × 大盘缩量，买在 ±1% 振动日。

这是用户 2026-12-28 指定的规则，不是已有策略页面的复刻：

  条件（T 日收盘可知）
    1. ETF 自身五态 == bottom_forming（Lifecycle，拆分前复权）
    2. 全市场成交额 20 日均额连续 5 个交易日下降（2026-12-28 用户改为「持续缩量」）
    3. 距 250 日收盘高点回撤落在 (-50%, -35%]
    4. 20 日已实现波动的 500 日分位 > 66%
    5. T 日涨跌幅在 ±1% 内
  交易
    T 日收盘买入；后续交易日起，盘中触及 +2% 止盈 / -2% 止损（同日双向按 -2%），
    都没有则第 3 个交易日收盘卖出。

三个口径决定必须写在数字前：
  - 五态、回撤、波动都用**份额拆分前复权**收盘，不含分红；状态由
    `market_lifecycle.Lifecycle` 因果重放，不用价格近似。
  - 「当天涨跌、波动分位、大盘 20/60 日量比」都以 T 日收盘定稿；T 日收盘买入
    在实盘里只能靠 14:57 的近似值抢跑，严格无前视的对照是 T+1 开盘买入。
  - 盘中阈值用日 K 的 high/low；开盘跳过阈值按开盘价成交；同日同时触及 +2%/-2%
    按 -2% 保守处理。净收益统一扣 15bp 往返（项目 ETF 信号的 COST_RT）。

用法（工作目录为项目根）：
    backend/.venv/Scripts/python.exe analysis/_diag_etf_bottom_quick_trade_20261228.py --asof 2026-12-28
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "analysis"))
os.chdir(ROOT)

import etf_lifecycle as EL
import trading_calendar as TC
from app.services.etf_adjust import load_adjusted
from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle

DATA = ROOT / "data"
OUT = DATA / ".scratch" / "etf_bottom_quick_trade_20261228.json"
EVENTS_OUT = DATA / ".scratch" / "etf_bottom_quick_trade_events_20261228.parquet"

LOW, DEEP = -0.35, -0.50          # (-50%, -35%]
VOL_HI = 0.66                     # 20 日波动的 500 日分位
CHG_LIMIT = 0.01                  # T 日涨跌幅绝对值
MKT_SHRINK = 0.90                 # 旧口径，仅作敏感性对照
SHRINK_DAYS = 5                   # 20 日均额连续下降的交易日数（新主口径）
HOLD_DAYS = 3
TP, SL = 0.02, -0.02
COST_RT = 0.0015                  # etf_theme_core.COST_RT
BAR_MIN = 500                     # 与 etf_lifecycle 同门槛
COMMODITY_FUTURES = {"159980.SZ", "159981.SZ", "159985.SZ"}


def simulate_exits(
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    entry: np.ndarray,
    start_k: int,
    hold_days: int = HOLD_DAYS,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """逐行模拟固定持有期内的 ±2% 退出，返回 (毛收益, 原因, 第几个交易日, 退出价)。

    行 i 是交易日，`entry` 是该行的入场价。`start_k` 是入场后第一个可卖交易日
    相对于 i 的偏移（T 日收盘买 -> 1；T+1 开盘买 -> 2）。缺失 OHLC 的那一天
    不成交但消耗持有日；三天都没有退出信号的记录为 pending。
    """
    n = len(c)
    exit_px = np.full(n, np.nan)
    reason = np.empty(n, dtype=object)
    reason[:] = ""
    exit_day = np.full(n, -1, dtype=int)
    entry = np.asarray(entry, dtype=float)
    tpx = entry * (1 + TP)
    slx = entry * (1 + SL)
    idx = np.arange(n)

    for k in range(start_k, start_k + hold_days):
        j = idx + k
        valid = j < n
        oj = np.full(n, np.nan)
        hj = np.full(n, np.nan)
        lj = np.full(n, np.nan)
        cj = np.full(n, np.nan)
        if valid.any():
            pos = j[valid]
            oj[valid], hj[valid], lj[valid], cj[valid] = o[pos], h[pos], l[pos], c[pos]
        active = np.isfinite(entry) & ~np.isfinite(exit_px)
        ok = active & np.isfinite(oj) & np.isfinite(hj) & np.isfinite(lj) & np.isfinite(cj)
        gap_tp = ok & (oj >= tpx)
        gap_sl = ok & (oj <= slx)
        inside = ok & ~gap_tp & ~gap_sl
        tie = inside & (hj >= tpx) & (lj <= slx)
        hit_sl = inside & ~tie & (lj <= slx)
        hit_tp = inside & ~tie & ~hit_sl & (hj >= tpx)
        is_time = inside & ~tie & ~hit_sl & ~hit_tp & (k == start_k + hold_days - 1)
        for mask, px, why in (
            (gap_tp, oj, "tp_gap"),
            (gap_sl, oj, "sl_gap"),
            (tie, slx, "sl_tie"),
            (hit_sl, slx, "sl"),
            (hit_tp, tpx, "tp"),
            (is_time, cj, "time"),
        ):
            exit_px[mask] = px[mask]
            reason[mask] = why
            exit_day[mask] = k

    gross = np.where(np.isfinite(entry), exit_px / entry - 1, np.nan)
    return gross, reason, exit_day, exit_px


def _self_test() -> None:
    """把四种路径钉在合成数据上：止盈、跳空止盈、同日双向、时间退出。"""
    def run(row: tuple[float, float, float, float], hold: int = 3):
        o = np.full(1 + hold, np.nan)
        h = np.full(1 + hold, np.nan)
        l = np.full(1 + hold, np.nan)
        c = np.full(1 + hold, np.nan)
        c[0] = 100.0
        o[1], h[1], l[1], c[1] = row
        for i in range(2, 1 + hold):
            o[i] = h[i] = l[i] = c[i] = 100.0
        entry = np.full(1 + hold, np.nan)
        entry[0] = 100.0
        return simulate_exits(o, h, l, c, entry, 1, hold)

    gross, why, day, _ = run((101.0, 103.0, 99.5, 102.0))
    assert why[0] == "tp" and math.isclose(gross[0], 0.02) and day[0] == 1, (gross, why, day)
    gross, why, day, _ = run((103.0, 104.0, 102.0, 103.0))
    assert why[0] == "tp_gap" and math.isclose(gross[0], 0.03), (gross, why)
    gross, why, day, _ = run((100.5, 103.0, 97.0, 99.0))
    assert why[0] == "sl_tie" and math.isclose(gross[0], -0.02), (gross, why)
    # 单测时间退出：日 1/2 都不触发，第 3 日收盘 99.5。
    o = np.full(4, np.nan)
    h = np.full(4, np.nan)
    l = np.full(4, np.nan)
    c = np.full(4, np.nan)
    c[0] = 100.0
    for i in (1, 2):
        o[i] = h[i] = l[i] = c[i] = 100.0
    o[3] = h[3] = l[3] = 100.0
    c[3] = 99.5
    entry = np.full(4, np.nan)
    entry[0] = 100.0
    gross, why, day, _ = simulate_exits(o, h, l, c, entry, 1)
    assert why[0] == "time" and math.isclose(gross[0], -0.005) and day[0] == 3, (gross, why, day)
    print("self-test OK: tp / tp_gap / sl_tie / time")


def _month_stats(
    x: pd.DataFrame,
    ret: str = "net",
    date_col: str = "date",
    gross_col: str = "gross",
) -> dict:
    """逐笔均值之外，再给按信号日、按自然月等权两种簇读数。"""
    v = x[ret].to_numpy(float)
    v = v[np.isfinite(v)]
    if len(v) == 0:
        return {"n": 0}
    dates = x.loc[np.isfinite(x[ret].to_numpy(float)), date_col].astype(str)
    out = {
        "n": len(v),
        "mean_bp": round(float(v.mean()) * 1e4, 1),
        "median_bp": round(float(np.median(v)) * 1e4, 1),
        "win_rate": round(float((v > 0).mean()), 3),
        "p10_bp": round(float(np.percentile(v, 10)) * 1e4, 1),
        "p90_bp": round(float(np.percentile(v, 90)) * 1e4, 1),
        "n_symbols": int(x.loc[np.isfinite(x[ret].to_numpy(float)), "symbol"].nunique()),
        "n_dates": int(dates.nunique()),
        "n_months": int(dates.str[:7].nunique()),
    }
    if gross_col in x.columns:
        g = x.loc[np.isfinite(x[ret].to_numpy(float)), gross_col].to_numpy(float)
        g = g[np.isfinite(g)]
        if len(g):
            out["gross_mean_bp"] = round(float(g.mean()) * 1e4, 1)

    def cluster(col: str) -> dict | None:
        means = x.loc[np.isfinite(x[ret].to_numpy(float))].assign(
            _k=lambda d: (
                d[col].astype(str).str[:10] if col == "date" else d[col].astype(str)
            )
        ).groupby("_k")[ret].mean()
        arr = means.to_numpy(float)
        if len(arr) < 2:
            return None
        se = arr.std(ddof=1) / math.sqrt(len(arr))
        return {
            "n_clusters": len(arr),
            "mean_bp": round(float(arr.mean()) * 1e4, 1),
            "t": round(float(arr.mean() / se), 2) if se > 0 else None,
        }

    for col, key in (("date", "date_cluster"), ("month", "month_cluster")):
        st = cluster(col)
        if st:
            out[key] = st
    return out


def _baseline_stats(store: dict[str, list[float]]) -> dict:
    n = sum(v[1] for v in store.values())
    if n == 0:
        return {"n": 0}
    total = sum(v[0] for v in store.values())
    wins = sum(v[2] for v in store.values())
    means = np.asarray([v[0] / v[1] for v in store.values() if v[1] > 0])
    out = {
        "n": int(n),
        "mean_bp": round(float(total / n) * 1e4, 1),
        "win_rate": round(float(wins / n), 3),
        "n_months": len(means),
    }
    if len(means) >= 2:
        se = means.std(ddof=1) / math.sqrt(len(means))
        out["month_mean_bp"] = round(float(means.mean()) * 1e4, 1)
        out["month_t"] = round(float(means.mean() / se), 2) if se > 0 else None
    return out


def _next_market_days(asof: str, n: int) -> list[str]:
    out: list[str] = []
    d = date.fromisoformat(asof)
    while len(out) < n:
        d += timedelta(days=1)
        if TC.is_market_day(d):
            out.append(d.isoformat())
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", help="YYYY-MM-DD；默认取数据最新交易日")
    args = ap.parse_args()
    _self_test()

    adj_all = load_adjusted(DATA)
    asof = args.asof or str(adj_all["date"].max())
    adj = adj_all.filter(pl.col("date") <= asof)
    if adj.height == 0:
        raise SystemExit(f"没有 <= {asof} 的 ETF 日K")
    meta = EL._classify()
    adj = (
        adj.join(meta, on="symbol", how="inner")
        .filter(~pl.col("symbol").is_in(list(COMMODITY_FUTURES)))
        .filter((pl.col("close") > 0) & (pl.col("volume") > 0))
        .unique(subset=["symbol", "date"], keep="last")
        .sort(["symbol", "date"])
    )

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
    reg["mkt_shrink5"] = reg["a20_down_streak"] >= SHRINK_DAYS
    reg["mkt_shrink10"] = reg["a20_down_streak"] >= 10
    reg["mkt_ratio90"] = reg["mkt_ratio"] <= MKT_SHRINK
    reg["mkt_ratio100"] = reg["mkt_ratio"] <= 1.0
    reg["mkt_term"] = (
        (reg["a5"] < reg["a10"]) & (reg["a10"] < reg["a20"]) & (reg["a20"] < reg["a60"])
    ).fillna(False)
    reg = reg[reg["date"] <= asof]
    ratio_map = dict(zip(reg["date"], reg["mkt_ratio"], strict=True))
    shrink5_map = dict(zip(reg["date"], reg["mkt_shrink5"], strict=True))
    if asof not in ratio_map:
        print(f"[warn] 市场数据没有 {asof}，该日市场条件按不可算处理")

    events: list[pd.DataFrame] = []
    current: list[pd.DataFrame] = []
    funnel = Counter()
    baseline = {
        "all": defaultdict(lambda: [0.0, 0, 0]),
        "quiet": defaultdict(lambda: [0.0, 0, 0]),
        "quiet_shrink": defaultdict(lambda: [0.0, 0, 0]),
    }
    n_symbols = 0

    for key, pl_sub in adj.group_by("symbol", maintain_order=True):
        sym = key[0] if isinstance(key, tuple) else key
        pl_sub = pl_sub.sort("date")
        if pl_sub.height < BAR_MIN:
            continue
        n_symbols += 1
        try:
            lc = Lifecycle(sym, pl_sub.select(["date", "close", "volume"]), DEFAULT_THRESHOLD, with_stats=False)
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

        bar_ok = np.arange(len(s)) >= BAR_MIN - 1
        cond_state = (s["state"] == "bottom_forming").to_numpy()
        cond_dd = ((s["dd"] <= LOW) & (s["dd"] > DEEP)).to_numpy()
        cond_vol = (s["volpct"] > VOL_HI).to_numpy()
        cond_chg = (s["ret"].abs() <= CHG_LIMIT).to_numpy()
        cond_mkt = s["mkt_shrink5"].to_numpy(dtype=bool)
        cond_ratio = (s["mkt_ratio"] <= MKT_SHRINK).to_numpy()
        for name, mask in (
            ("etf_days_total", bar_ok),
            ("state_bottom", bar_ok & cond_state),
            ("plus_dd", bar_ok & cond_state & cond_dd),
            ("plus_vol", bar_ok & cond_state & cond_dd & cond_vol),
            ("plus_chg", bar_ok & cond_state & cond_dd & cond_vol & cond_chg),
            ("plus_shrink5", bar_ok & cond_state & cond_dd & cond_vol & cond_chg & cond_mkt),
            ("plus_ratio90", bar_ok & cond_state & cond_dd & cond_vol & cond_chg & cond_ratio),
            ("plus_ratio95", bar_ok & cond_state & cond_dd & cond_vol & cond_chg
             & (s["mkt_ratio"] <= 0.95).to_numpy()),
            ("plus_ratio100", bar_ok & cond_state & cond_dd & cond_vol & cond_chg
             & (s["mkt_ratio"] <= 1.0).to_numpy()),
        ):
            funnel[name] += int(mask.sum())

        o = s["open"].to_numpy(float)
        h = s["high"].to_numpy(float)
        l = s["low"].to_numpy(float)
        c = s["close"].to_numpy(float)
        entry = c
        gross, why, exit_day, exit_px = simulate_exits(o, h, l, c, entry, 1)
        net = gross - COST_RT
        open_next = np.r_[o[1:], np.nan]
        gross_o, why_o, _, exit_px_o = simulate_exits(o, h, l, c, open_next, 2)
        net_o = gross_o - COST_RT

        # 逐笔事件只存“其余四条全过”的，市场条件留给后面做敏感性。
        mask_pre = bar_ok & cond_state & cond_dd & cond_vol & cond_chg
        pos = np.where(mask_pre)[0]
        if len(pos):
            ev = s.iloc[pos].copy()
            ev["entry_close"] = c[pos]
            ev["tp_px"] = c[pos] * (1 + TP)
            ev["sl_px"] = c[pos] * (1 + SL)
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
            events.append(ev)

        # 当日截面：不要求有未来收益。
        cur_pos = np.where((s["date"].to_numpy() == asof) & bar_ok)[0]
        if len(cur_pos):
            current.append(s.iloc[cur_pos].copy())

        # 对照组：同规则（T 收盘买、±2%、3 日）但不过状态/位置/波动条件。
        for name, env_mask in (
            ("all", np.ones(len(s), dtype=bool)),
            ("quiet", cond_chg),
            ("quiet_shrink", cond_chg & cond_mkt),
        ):
            comp = bar_ok & env_mask & np.isfinite(net)
            if not comp.any():
                continue
            month = s.loc[comp, "date"].str[:7].to_numpy()
            vals = net[comp]
            wins = (vals > 0).astype(int)
            g = (
                pd.DataFrame({"month": month, "net": vals, "win": wins})
                .groupby("month")
                .agg(sum_net=("net", "sum"), n=("net", "size"), win=("win", "sum"))
            )
            for m, row in g.iterrows():
                baseline[name][str(m)][0] += float(row["sum_net"])
                baseline[name][str(m)][1] += int(row["n"])
                baseline[name][str(m)][2] += int(row["win"])

    if not events:
        raise SystemExit("没有事件")
    evd = pd.concat(events, ignore_index=True)
    cur = pd.concat(current, ignore_index=True) if current else pd.DataFrame()
    evd["month"] = evd["date"].str[:7]
    mkt_feats = reg[
        ["date", "a5", "a10", "a20", "a60", "a20_down_streak",
         "mkt_shrink10", "mkt_ratio90", "mkt_ratio100", "mkt_term"]
    ].rename(columns={
        "a5": "mkt_a5", "a10": "mkt_a10", "a20": "mkt_a20", "a60": "mkt_a60",
        "a20_down_streak": "mkt_a20_down_streak",
    })
    evd = evd.merge(mkt_feats, on="date", how="left")
    if len(cur):
        cur = cur.merge(mkt_feats, on="date", how="left")
    latest_p = DATA / "etf_lifecycle" / "latest.json"
    latest_j = None
    latest_symbols: set[str] = set()
    if latest_p.exists():
        latest_j = json.loads(latest_p.read_text(encoding="utf-8"))
        latest_symbols = {x["symbol"] for x in latest_j.get("items", [])}
    if len(cur):
        cur["theme"] = [EL.theme_of(n) for n in cur["name"]]
        cur["category"] = [EL.category_of(t) for t in cur["theme"]]
        cur["in_lifecycle_page"] = cur["symbol"].isin(latest_symbols)
        for col in ("state", "dd", "volpct", "ret"):
            cur[f"cond_{col}"] = (
                cur[col] == "bottom_forming" if col == "state"
                else (cur[col] <= LOW) & (cur[col] > DEEP) if col == "dd"
                else cur[col] > VOL_HI if col == "volpct"
                else cur[col].abs() <= CHG_LIMIT
            )
        cur["pass_pre_mkt"] = (
            cur["cond_state"] & cur["cond_dd"] & cur["cond_volpct"] & cur["cond_ret"]
        )
        cur["pass_shrink5"] = cur["pass_pre_mkt"] & cur["mkt_shrink5"].fillna(False).astype(bool)
        cur["pass_mkt90"] = cur["pass_pre_mkt"] & (cur["mkt_ratio"] <= MKT_SHRINK)
        cur["pass_mkt95"] = cur["pass_pre_mkt"] & (cur["mkt_ratio"] <= 0.95)
        cur["pass_mkt100"] = cur["pass_pre_mkt"] & (cur["mkt_ratio"] <= 1.0)
        cur["tp_px"] = cur["close"] * (1 + TP)
        cur["sl_px"] = cur["close"] * (1 + SL)

    def records(df: pd.DataFrame, cols: list[str]) -> list[dict]:
        if not len(df):
            return []
        return json.loads(df[cols].to_json(orient="records", force_ascii=False))

    def sample_stats(mask: pd.Series) -> dict:
        x = evd[mask]
        completed = x[x["net"].notna()]
        out = _month_stats(completed)
        out["n_signals"] = len(x)
        out["pending"] = int(x["net"].isna().sum())
        if len(completed):
            out["exit_reason"] = {
                k: {"n": len(v),
                    "mean_bp": round(float(v["net"].mean()) * 1e4, 1)}
                for k, v in completed.groupby("exit_reason")
            }
        if "gross" in completed.columns:
            out["gross_mean_bp"] = round(float(completed["gross"].mean()) * 1e4, 1)
        if len(completed):
            alt = completed[completed["net_t1open"].notna()]
            out["t1open"] = _month_stats(alt, "net_t1open", "date", "gross_t1open")
        return out

    market_asof = None
    if asof in set(reg["date"]):
        row = reg.loc[reg["date"] == asof].iloc[-1]
        market_asof = {
            "total_amount": float(row["total_amount"]),
            "a5": float(row["a5"]),
            "a10": float(row["a10"]),
            "a20": float(row["a20"]),
            "a60": float(row["a60"]),
            "ratio": float(row["mkt_ratio"]) if np.isfinite(row["mkt_ratio"]) else None,
            "a20_down_streak": int(row["a20_down_streak"]),
            "shrink5": bool(row["mkt_shrink5"]),
            "shrink10": bool(row["mkt_shrink10"]),
            "term": bool(row["mkt_term"]),
        }
    market_masks = {
        "shrink5": evd["mkt_shrink5"].fillna(False).astype(bool),
        "shrink10": evd["mkt_shrink10"].fillna(False).astype(bool),
        "term": evd["mkt_term"].fillna(False).astype(bool),
        "ratio90": (evd["mkt_ratio"] <= 0.90).fillna(False),
        "ratio95": (evd["mkt_ratio"] <= 0.95).fillna(False),
        "ratio100": (evd["mkt_ratio"] <= 1.0).fillna(False),
        "none": pd.Series(True, index=evd.index),
    }

    summary = {
        "asof": asof,
        "rule": {
            "universe": "etf_lifecycle._classify() 股票型 ETF，剔除商品期货代码；信号日至少 500 根日K",
            "state": "Lifecycle(DEFAULT_THRESHOLD) state == bottom_forming（拆分前复权、因果重放）",
            "dd": "close / rolling250_max - 1 in (-50%, -35%]",
            "volpct": "20日收益std的 rolling500 rank(pct=True) > 0.66",
            "day_chg": "close/prev_close - 1 绝对值 <= 1%",
            "market_shrink": "regime_history.total_amount 的 20 日均额连续 5 个交易日下降",
            "entry": "T日收盘价（用户选定；含收盘后数据的抢跑，另给T+1开盘对照）",
            "exit": "后续1~3个交易日；+2% / -2%；同日双向按-2%；第3日收盘无条件",
            "gap": "开盘跳过阈值按开盘价成交",
            "cost_rt": COST_RT,
        },
        "data": {
            "etf_symbols": n_symbols,
            "etf_rows": int(adj.height),
            "first": str(adj["date"].min()),
            "last": str(adj["date"].max()),
            "market_asof": market_asof,
            "market_ratio_full": (
                {"n": int(reg["mkt_ratio"].notna().sum()),
                 "first": str(reg.loc[reg["mkt_ratio"].notna(), "date"].min()),
                 "last": str(reg.loc[reg["mkt_ratio"].notna(), "date"].max())}
                if reg["mkt_ratio"].notna().any() else None
            ),
            "events_first": str(evd["date"].min()),
            "events_last": str(evd["date"].max()),
        },
        "funnel_etf_days": dict(funnel),
        "primary_shrink5": sample_stats(market_masks["shrink5"]),
        "market_sensitivity": {k: sample_stats(v) for k, v in market_masks.items()},
        "baseline": {k: _baseline_stats(v) for k, v in baseline.items()},
        "current": {
            "rows": len(cur),
            "states": ({str(k): int(v) for k, v in cur["state"].value_counts().items()}
                       if len(cur) else {}),
            "funnel": ({
                "bar_ok": len(cur),
                "state_bottom": int((cur["cond_state"]).sum()),
                "plus_dd": int((cur["cond_state"] & cur["cond_dd"]).sum()),
                "plus_vol": int((cur["cond_state"] & cur["cond_dd"] & cur["cond_volpct"]).sum()),
                "plus_chg": int((cur["cond_state"] & cur["cond_dd"] & cur["cond_volpct"]
                                 & cur["cond_ret"]).sum()),
                "plus_shrink5": int(cur["pass_shrink5"].sum()),
                "plus_ratio90": int(cur["pass_mkt90"].sum()),
                "plus_ratio95": int(cur["pass_mkt95"].sum()),
                "plus_ratio100": int(cur["pass_mkt100"].sum()),
                "in_lifecycle_page": int(cur["in_lifecycle_page"].sum()),
            } if len(cur) else {}),
            "pass_pre_mkt": records(
                cur[cur["pass_pre_mkt"]].sort_values("dd") if len(cur) else cur,
                ["symbol", "name", "theme", "category", "state", "close", "dd", "volpct",
                 "ret", "mkt_ratio", "in_lifecycle_page", "tp_px", "sl_px"],
            ),
            "pass_shrink5": records(
                cur[cur["pass_shrink5"]].sort_values("dd") if len(cur) else cur,
                ["symbol", "name", "theme", "category", "state", "close", "dd", "volpct",
                 "ret", "mkt_ratio", "mkt_a20_down_streak", "mkt_term",
                 "in_lifecycle_page", "tp_px", "sl_px"],
            ),
            "pass_mkt90": records(
                cur[cur["pass_mkt90"]].sort_values("dd") if len(cur) else cur,
                ["symbol", "name", "theme", "category", "state", "close", "dd", "volpct",
                 "ret", "mkt_ratio", "in_lifecycle_page", "tp_px", "sl_px"],
            ),
            "pass_mkt95": records(
                cur[cur["pass_mkt95"]].sort_values("dd") if len(cur) else cur,
                ["symbol", "name", "theme", "category", "state", "close", "dd", "volpct",
                 "ret", "mkt_ratio", "in_lifecycle_page", "tp_px", "sl_px"],
            ),
            "next_days": _next_market_days(asof, HOLD_DAYS),
            "market": market_asof,
        },
        "self_test": "tp / tp_gap / sl_tie / time",
    }
    # 与 /lifecycle 当前页对账：状态应逐只相同；只在两者都有的标的上比较。
    if latest_j is not None and len(cur):
        if str(latest_j.get("as_of")) == asof:
            lm = {x["symbol"]: x.get("state") for x in latest_j.get("items", [])}
            common = cur[cur["symbol"].isin(lm)]
            bad = common[common["state"] != common["symbol"].map(lm)]
            summary["validation"] = {
                "lifecycle_asof_match": True,
                "common_symbols": len(common),
                "state_mismatches": len(bad),
                "mismatch_symbols": bad["symbol"].tolist()[:20],
                "lifecycle_item_count": len(lm),
            }
        else:
            summary["validation"] = {
                "lifecycle_asof_match": False,
                "lifecycle_as_of": latest_j.get("as_of"),
            }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    keep = [
        c for c in (
            "symbol", "name", "date", "month", "state", "dd", "volpct", "ret",
            "mkt_ratio", "mkt_shrink5", "mkt_shrink10", "mkt_term",
            "mkt_a20", "mkt_a60", "mkt_a20_down_streak",
            "entry_close", "tp_px", "sl_px", "exit_date", "exit_px", "exit_reason", "exit_day",
            "gross", "net", "pending", "entry_next_open", "gross_t1open", "net_t1open",
            "exit_reason_t1open", "pending_t1open",
        ) if c in evd.columns
    ]
    evd[keep].to_parquet(EVENTS_OUT, index=False)
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    print(f"\n写出 {OUT} / {EVENTS_OUT}")


if __name__ == "__main__":
    main()
