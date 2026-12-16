# -*- coding: utf-8 -*-
"""2026-12-16 生命周期横盘破位：假设向下，多久重新震荡（事件研究，可复现）。

数据：data/index_history/{sym}.parquet（截至 2026-12-15 收盘）、
      data/regime_history/part.parquet（全市场成交额，2005 起）。
口径：backend/app/services/market_lifecycle.py 的 Lifecycle（因果重放五态机，θ=25%）。
运行：backend/.venv/Scripts/python.exe analysis/_diag_lifecycle_breakdown_20261216.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import numpy as np
import pandas as pd
import polars as pl

from app.services.market_lifecycle import Lifecycle

SYMS = {
    "000001.SH": "上证",
    "000300.SH": "沪深300",
    "000905.SH": "中证500",
    "000852.SH": "中证1000",
    "399006.SZ": "创业板",
}
THETA = 0.25


def load_lifecycle(sym: str, theta: float = THETA):
    frame = pl.read_parquet(ROOT / f"data/index_history/{sym}.parquet")
    lc = Lifecycle(sym, frame, threshold=theta)
    df = pd.DataFrame(
        {
            "date": lc.dates,
            "close": lc.close,
            "volume": lc.volume,
            "state": [p.state for p in lc.points],
            "since_i": [p.since_index for p in lc.points],
            "high_px": [p.high_px for p in lc.points],
        }
    )
    return lc, df


def runs_of(states):
    runs, s, n = [], 0, len(states)
    for i in range(1, n + 1):
        if i == n or states[i] != states[s]:
            runs.append((states[s], s, i - 1))
            s = i
    return runs


def rolling_range(close, w):
    s = pd.Series(close)
    hi, lo = s.rolling(w).max(), s.rolling(w).min()
    return ((hi - lo) / lo).to_numpy()


def summarize(s):
    s = pd.Series(s).dropna()
    if len(s) == 0:
        return {"n": 0}
    return {
        "n": int(len(s)),
        "median": round(float(s.median()), 1),
        "q25": round(float(s.quantile(0.25)), 1),
        "q75": round(float(s.quantile(0.75)), 1),
        "p90": round(float(s.quantile(0.9)), 1),
        "min": round(float(s.min()), 1),
        "max": round(float(s.max()), 1),
    }


def dedup_by_month(df, date_col, prefer_col="sym"):
    df = df.copy()
    df["ym"] = df[date_col].str[:7]
    df["pref"] = (df[prefer_col] == "000001.SH").astype(int)
    return df.sort_values(["ym", "pref"], ascending=[True, False]).drop_duplicates("ym").drop(columns=["ym", "pref"])


def current_snapshot():
    lc, df = load_lifecycle("000001.SH")
    c = df["close"].to_numpy(float)
    dates = df["date"].tolist()
    i = len(dates) - 1
    a = int(df["since_i"].iloc[i])
    hi = df["high_px"].iloc[i]
    seg = c[a : i + 1]
    st = lc.state
    return {
        "as_of": dates[i],
        "state": df["state"].iloc[i],
        "since": dates[a],
        "age_days": int(i - a),
        "close": round(float(c[i]), 2),
        "top_px": round(float(hi), 2),
        "drawdown": round(float(c[i] / hi - 1), 4),
        "toward_px": round(float(st.toward_px), 2),
        "back_px": round(float(st.back_px), 2),
        "box_hi": round(float(seg.max()), 2),
        "box_hi_date": dates[a + int(np.argmax(seg))],
        "box_lo": round(float(seg.min()), 2),
        "box_lo_date": dates[a + int(np.argmin(seg))],
        "rr20": round(float(rolling_range(c, 20)[i]), 4),
        "rr60": round(float(rolling_range(c, 60)[i]), 4),
        "stale_after_days": st.stale_after_days,
        "state_age_pct": round(float(st.age_pct), 3) if st.age_pct is not None else None,
    }


def breakdown_events(theta=THETA):
    """所有 顶部形成 -> 下行 的转移；给出下行段停留与相似形态子集。"""
    rows = []
    for sym in SYMS:
        lc, df = load_lifecycle(sym, theta)
        c = df["close"].to_numpy(float)
        dts = df["date"].tolist()
        st = df["state"].tolist()
        vol = df["volume"].to_numpy(float)
        rr60 = rolling_range(c, 60)
        runs = runs_of(st)
        for k in range(len(runs) - 1):
            s0, a, b = runs[k]
            s1, na, nb = runs[k + 1]
            if s0 != "top_forming" or s1 != "downtrend":
                continue
            v20 = np.nanmean(vol[max(0, na - 20) : na])
            v60 = np.nanmean(vol[max(0, na - 60) : na])
            rows.append(
                {
                    "sym": sym,
                    "name": SYMS[sym],
                    "confirm_date": dts[na],
                    "age_at_confirm": na - a,
                    "entry_dd": round(float(c[na] / df["high_px"].iloc[na] - 1), 4),
                    "pre60_range": round(float(rr60[na - 1]), 4) if na >= 59 else None,
                    "vol_ratio_20_60": round(float(v20 / v60), 3) if v60 else None,
                    "dn_days": nb - na + 1,
                    "trough_off": int(np.argmin(c[na : nb + 1])),
                    "bottom_forming_date": dts[nb],
                    "exit_state": st[nb + 1] if nb + 1 < len(st) else None,
                }
            )
    ev = pd.DataFrame(rows)
    ded = dedup_by_month(ev, "confirm_date")
    return ev, ded


def robustness():
    out = {}
    for th in (0.20, 0.225, 0.25, 0.275, 0.30):
        ev, ded = breakdown_events(th)
        sim = ded[(ded["age_at_confirm"] >= 80) & (ded["pre60_range"] <= 0.20)]
        out[str(th)] = {
            "all": summarize(ded["dn_days"]),
            "similar": summarize(sim["dn_days"]),
        }
    return out


def pattern_forward():
    """当前同型点（首次满足）：顶部形成 age>=90，回撤 -16%~-13%，段内低点 <=-15%，自低点反弹 3%~8%。
    不预设方向，统计其后 20/40/60/90 日内是否确认下行、是否进入底部形成。
    """
    rows = []
    for sym in SYMS:
        lc, df = load_lifecycle(sym)
        c = df["close"].to_numpy(float)
        dts = df["date"].tolist()
        st = df["state"].tolist()
        h = df["high_px"].to_numpy(float)
        dd = c / h - 1
        runs = runs_of(st)
        for k in range(len(runs)):
            s0, a, b = runs[k]
            if s0 != "top_forming":
                continue
            nxt = runs[k + 1][0] if k + 1 < len(runs) else None
            na = runs[k + 1][1] if k + 1 < len(runs) else None
            nb = runs[k + 1][2] if k + 1 < len(runs) else None
            tm = None
            for t in range(a + 90, b + 1):
                seglow = c[a : t + 1].min()
                lowd = seglow / h[t] - 1
                bounce = c[t] / seglow - 1
                if -0.16 <= dd[t] <= -0.13 and lowd <= -0.15 and 0.03 <= bounce <= 0.08:
                    tm = t
                    break
            if tm is None:
                continue
            n = len(c)

            def hit(state, days):
                return any(x == state for x in st[tm + 1 : min(n, tm + days + 1)])

            rows.append(
                {
                    "sym": sym,
                    "name": SYMS[sym],
                    "match_date": dts[tm],
                    "age": tm - a,
                    "dd": round(float(dd[tm]), 4),
                    "low_dd": round(float(c[a : tm + 1].min() / h[tm] - 1), 4),
                    "bounce": round(float(c[tm] / c[a : tm + 1].min() - 1), 4),
                    "next_state": nxt,
                    "hit_down_20": hit("downtrend", 20),
                    "hit_down_40": hit("downtrend", 40),
                    "hit_down_60": hit("downtrend", 60),
                    "hit_down_90": hit("downtrend", 90),
                    "days_to_confirm": (na - tm) if nxt == "downtrend" else None,
                    "days_to_bf": (nb - tm) if nxt == "downtrend" else None,
                }
            )
    r = pd.DataFrame(rows)
    ded = dedup_by_month(r, "match_date")
    return ded


def amount_diagnostics():
    reg = pd.read_parquet(ROOT / "data/regime_history/part.parquet", columns=["date", "total_amount"])
    reg["date"] = reg["date"].astype(str)
    am = reg["total_amount"].to_numpy(float)
    lc, df = load_lifecycle("000001.SH")
    dates = df["date"].tolist()
    a = int(df["since_i"].iloc[-1])
    i = len(dates) - 1
    by_date = reg.set_index("date")["total_amount"]
    amt = np.array([by_date.get(d, np.nan) for d in dates], dtype=float)
    return {
        "last20_mean_trillion": round(float(np.nanmean(am[-20:]) / 1e12), 3),
        "first20_of_top_forming_mean_trillion": round(float(np.nanmean(amt[a : a + 20]) / 1e12), 3),
        "last5_mean_trillion": round(float(np.nanmean(am[-5:]) / 1e12), 3),
        "last_day_trillion": round(float(am[-1] / 1e12), 3),
        "last20_over_prior20": round(float(np.mean(am[-20:]) / np.mean(am[-40:-20])), 3),
        "last20_over_prior60": round(float(np.mean(am[-20:]) / np.mean(am[-80:-20])), 3),
        "may_mean_trillion": round(float(reg[reg["date"].str[:7] == "2026-05"]["total_amount"].mean() / 1e12), 3),
        "dec_mean_trillion": round(float(reg[reg["date"].str[:7] == "2026-12"]["total_amount"].mean() / 1e12), 3),
    }


def main():
    snap = current_snapshot()
    ev, ded = breakdown_events()
    sim = ded[(ded["age_at_confirm"] >= 80) & (ded["pre60_range"] <= 0.20)]
    pat = pattern_forward()
    out = {
        "current": snap,
        "events_raw": int(len(ev)),
        "events_dedup": int(len(ded)),
        "all_dwell": summarize(ded["dn_days"]),
        "all_trough_off": summarize(ded["trough_off"]),
        "all_cdf": {str(n): round(float((ded["dn_days"] <= n).mean()), 3) for n in (10, 20, 30, 45, 60, 90)},
        "similar_n": int(len(sim)),
        "similar_dwell": summarize(sim["dn_days"]),
        "similar_trough_off": summarize(sim["trough_off"]),
        "similar_cdf": {str(n): round(float((sim["dn_days"] <= n).mean()), 3) for n in (20, 45, 60, 90)},
        "robustness": robustness(),
        "pattern_forward": {
            "n": int(len(pat)),
            "next_state": pat["next_state"].fillna("censored").value_counts().to_dict(),
            "hit_down": {k: f"{int(pat[k].sum())}/{len(pat)}" for k in ("hit_down_20", "hit_down_40", "hit_down_60", "hit_down_90")},
            "days_to_confirm": summarize(pat["days_to_confirm"]),
            "days_to_bf": summarize(pat["days_to_bf"]),
        },
        "amount": amount_diagnostics(),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
