"""Tier-breach / account-level study for the limited-inventory T harvest (2026-12-11).

Why: the per-trade identity E = p*s - (1-p)*tail is correct per trade, but the account's
outcome is driven by *how many tiers get filled* before the first clear. Tier fills are
endogenous to the tail: the deeper the trend, the more tiers, and the tier entries are
exactly the worst ones. This script measures that directly.

Rule modelled (same as docs/structural-edge/etf-t-harvest.md):
  tier1 at close, tier2 at -2%, tier3 at -4% (from tier1); each tier sells at +1.2% (or 1.5%)
  intraday high. Conservative tie-break: if a day touches both the add-level and the
  take-profit, assume the add happened first.
  Book marked to close at day H (no stop loss = the strategy's actual design).

Outputs:
  - P(tier2), P(tier3) filled within H days
  - book return at day H (equal weight over filled tiers), mean / median / p10
  - same, conditioned on the 2026-12-11 state bucket
Run on long index history (proxy) and on the 13-month ETF panel (real instruments).
"""
from __future__ import annotations

import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "analog" / "tier_breach_20261211.json"
COST = 0.0002
TIER_GAP = 0.02
TGT = 0.012
H = 40

CARRIERS = {
    "000300.SH": "沪深300",
    "000905.SH": "中证500",
    "000852.SH": "中证1000",
    "399006.SZ": "创业板",
    "000688.SH": "科创50",
    "000819.SH": "有色",
    "399998.SZ": "煤炭",
    "000932.SH": "消费",
}

ETF_POOL = {
    "512400.SH": "有色",
    "515220.SH": "煤炭",
    "510300.SH": "沪深300",
    "510500.SH": "中证500",
    "512200.SH": "地产",
    "159819.SZ": "计算机",
    "159915.SZ": "创业板",
    "588000.SH": "科创50",
    "515450.SH": "红利低波",
    "513310.SH": "中韩半导体",
}


def load_index(sym: str) -> pd.DataFrame:
    df = pd.read_parquet(IDX / f"{sym}.parquet")
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values("date").reset_index(drop=True)


def book_sim(close: np.ndarray, high: np.ndarray, low: np.ndarray, mask: np.ndarray, stride: int) -> dict:
    idx = np.flatnonzero(mask)[::stride]
    rows = []
    for i in idx:
        if i + H >= len(close):
            continue
        legs = [{"px": close[i], "exit": None}]
        for j in range(i + 1, i + H + 1):
            # add first (conservative): a tier fills only if the add level is touched
            if len(legs) < 3 and low[j] <= legs[-1]["px"] * (1 - TIER_GAP):
                legs.append({"px": legs[-1]["px"] * (1 - TIER_GAP), "exit": None})
            for leg in legs:
                if leg["exit"] is None and high[j] >= leg["px"] * (1 + TGT):
                    leg["exit"] = leg["px"] * (1 + TGT)
        rs = []
        for leg in legs:
            px_out = leg["exit"] if leg["exit"] is not None else close[i + H]
            rs.append(px_out / leg["px"] - 1 - COST)
        rows.append((len(legs), float(np.mean(rs)), float(min(rs))))
    if not rows:
        return {"n": 0}
    a = np.array([x[1] for x in rows])
    f = np.array([x[0] for x in rows])
    w = np.array([x[2] for x in rows])
    lo, hi = boot_ci(a, block=40)
    return {
        "n": int(len(a)),
        "p2": float((f >= 2).mean()),
        "p3": float((f >= 3).mean()),
        "book_mean": float(a.mean()),
        "book_ci": [lo, hi],
        "book_med": float(np.median(a)),
        "book_p10": float(np.percentile(a, 10)),
        "leg_worst_mean": float(w.mean()),
    }


def boot_ci(x: np.ndarray, block: int = 40, n_boot: int = 1500, seed: int = 11) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    n = len(x)
    if n < block * 2:
        return float("nan"), float("nan")
    nb = int(np.ceil(n / block))
    means = np.empty(n_boot)
    for k in range(n_boot):
        starts = rng.integers(0, n - block, nb)
        means[k] = np.concatenate([x[s : s + block] for s in starts])[:n].mean()
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def main() -> None:
    out: dict = {"index": {}, "etf": {}}

    # state mask from 沪深300
    bench = load_index("000300.SH")
    c = bench["close"]
    r = c.pct_change()
    dd250 = c / c.rolling(250, min_periods=120).max() - 1
    px_ma60 = c / c.rolling(60).mean() - 1
    vol20 = r.rolling(20).std() * np.sqrt(252)
    vol_pct = vol20.rolling(750, min_periods=250).rank(pct=True)
    state = (dd250.between(-0.32, -0.12) & (px_ma60 < 0) & (vol_pct > 0.60)).fillna(False).values

    print("== index proxy, TIER GAP 2%, TGT 1.2%, H=40 ==")
    for sym, name in CARRIERS.items():
        px = load_index(sym)
        m = pd.DataFrame({"date": bench["date"]}).merge(px, on="date", how="left")
        cc, hh, ll = m["close"].values, m["high"].values, m["low"].values
        ok = ~np.isnan(cc)
        allst = book_sim(np.nan_to_num(cc), np.nan_to_num(hh), np.nan_to_num(ll), ok, 1)
        sub = book_sim(np.nan_to_num(cc), np.nan_to_num(hh), np.nan_to_num(ll), ok & state, 1)
        out["index"][name] = {"all": allst, "state": sub, "since": str(px["date"].min().date())}
        print(
            f"{name:8s} all n={allst['n']:4d} p2={allst['p2']:.2f} p3={allst['p3']:.2f} "
            f"book={allst['book_mean']:+.2%} [{allst['book_ci'][0]:+.2%},{allst['book_ci'][1]:+.2%}] p10={allst['book_p10']:+.2%} | "
            f"state n={sub['n']:3d} p3={sub['p3']:.2f} "
            f"book={sub['book_mean']:+.2%} [{sub['book_ci'][0]:+.2%},{sub['book_ci'][1]:+.2%}] p10={sub['book_p10']:+.2%}"
        )

    # ---- ETF panel (real instruments, 13 months)
    con = duckdb.connect()
    e = "read_parquet('data/kline_etf_enriched/date=*/part.parquet', union_by_name=true)"
    syms = tuple(ETF_POOL)
    etf = con.execute(
        f"select symbol,date,open,high,low,close,amount from {e} where symbol in {syms} order by symbol,date"
    ).df()
    etf["date"] = pd.to_datetime(etf["date"])
    print("\n== ETF panel (2025-11..2026-12, real) ==")
    for sym, name in ETF_POOL.items():
        g = etf[etf["symbol"] == sym].reset_index(drop=True)
        if g.empty:
            continue
        cc, hh, ll = g["close"].values, g["high"].values, g["low"].values
        st = book_sim(cc, hh, ll, np.ones(len(g), bool), 1)
        amp = (g["high"] / g["low"].replace(0, np.nan) - 1).rolling(20).median().iloc[-1]
        dd = g["close"].iloc[-1] / g["close"].cummax().iloc[-1] - 1
        out["etf"][name] = {
            **st,
            "price": float(g["close"].iloc[-1]),
            "amp20_med": float(amp) if amp == amp else None,
            "amt_cny": float(g["amount"].tail(20).mean()),
            "dd_max": float(dd),
            "last": str(g["date"].iloc[-1].date()),
        }
        print(
            f"{name:8s} px={g['close'].iloc[-1]:.3f} amp={amp:.2%} amt={g['amount'].tail(20).mean()/1e8:5.2f}亿 "
            f"n={st['n']:3d} p2={st['p2']:.2f} p3={st['p3']:.2f} book={st['book_mean']:+.2%} "
            f"p10={st['book_p10']:+.2%}"
        )

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}")


if __name__ == "__main__":
    main()
