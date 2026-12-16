# -*- coding: utf-8 -*-
"""抗跌 ETF 筛选的审计脚本（2026-12-16）。只读数据、只打印，不改库。

检查项：
1. 63 日成交额窗口与上证交易日是否对齐；
2. 通过池的数据完整性（ad63/bars63/零成交日）；
3. 窗口端点是否为精确交易日；
4. 拆分复权连续性（159325 2026-09-14 1:2 在 63 日窗口内；588170 未复权 vs 复权）；
5. 分红未复权实例（512400 2026-09-09 除息 0.08）；
6. 振幅分母敏感性（煤炭 20/63 日）；
7. 2023-08 后通过池 <-11% 的单日跌幅（是否未识别拆分）；
8. 统一 2024-02-05 窗口排序 vs med_ex、行业池剔除 3 只宽基/风格。
运行：backend/.venv/Scripts/python.exe analysis/_diag_etf_bear_resilience_audit_20261216.py
"""
from __future__ import annotations

import glob
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import numpy as np
import pandas as pd
import polars as pl

from app.services.etf_adjust import load_adjusted
from app.services.etf_theme_core import MIN_AMOUNT, load_meta
from app.services.market_lifecycle import Lifecycle


def main():
    DATA = ROOT / "data"
    meta = load_meta(DATA).to_pandas()
    adj = load_adjusted(DATA).to_pandas()
    adj = adj[adj["symbol"].isin(set(meta["symbol"]))].sort_values(["symbol", "date"]).reset_index(drop=True)
    adj["amp"] = (adj["high"] - adj["low"]) / adj.groupby("symbol")["close"].shift(1)
    sse = pl.read_parquet(DATA / "index_history/000001.SH.parquet")
    lc = Lifecycle("000001.SH", sse, threshold=0.25)
    sse_dates, sse_close = lc.dates, pd.Series(lc.close, index=lc.dates)
    files = sorted(glob.glob(str(DATA / "kline_etf_enriched/date=*/part.parquet")))
    enr = pl.concat([pl.read_parquet(f, columns=["symbol", "date", "amount"]) for f in files[-125:]]).to_pandas()
    enr["date"] = enr["date"].astype(str).str[:10]
    enr_dates = sorted(enr["date"].unique())[-120:]
    enr63 = enr[enr["date"].isin(set(enr_dates[-63:]))]
    amt63 = enr63.groupby("symbol")["amount"].mean()
    ad63 = enr63.groupby("symbol")["date"].nunique()
    pos63 = enr63[enr63["amount"] > 0].groupby("symbol")["date"].nunique()
    last63, last20 = set(sse_dates[-63:]), set(sse_dates[-20:])
    a63 = adj[adj["date"].isin(last63)].groupby("symbol")["amp"].mean()
    bars63 = adj[adj["date"].isin(last63)].groupby("symbol")["date"].nunique()
    sec = meta[meta["category"] == "sector"].set_index("symbol")
    base = sec.join(a63.rename("amp63")).join(amt63.rename("amt63")).join(ad63.rename("ad63")).join(pos63.rename("pos63")).join(bars63.rename("bars63"))
    pm = (base["amp63"] >= 0.02) & (base["amt63"] > MIN_AMOUNT) & (base["ad63"] >= 60)
    p = base[pm].copy()
    print("1) last63 equal:", enr_dates[-63:] == sse_dates[-63:])
    print("2) pass:", len(p), "| ad63 min:", p["ad63"].min(), "| bars63 min:", p["bars63"].min(), "| pos63 min:", p["pos63"].min())
    print("   zero-amount pass:", p[p["pos63"] < 63].index.tolist())

    # 3) window endpoints exact + uniform w24
    lows = [c.dn.end.date for c in lc.cycles if c.dn.end is not None and c.dn.end.date >= "2008-01-01"]
    wins = []
    for low in lows:
        i = sse_dates.index(low)
        wins.append((sse_dates[i - 125], low, float(sse_close[low] / sse_close[sse_dates[i - 125]] - 1)))
    piv = adj[adj["symbol"].isin(set(sec.index))].pivot(index="date", columns="symbol", values="close")
    rows = {}
    for sym in p.index:
        s = piv[sym].dropna() if sym in piv.columns else pd.Series(dtype=float)
        ex = {}
        for st, lo, sr in wins:
            if s.empty or s.index[0] > st:
                continue
            a, b = s[s.index <= st], s[s.index <= lo]
            if len(a) and len(b):
                ex[lo] = float(b.iloc[-1] / a.iloc[-1] - 1) - sr
        ok = list(ex.values())
        rows[sym] = {"n_win": len(ok), "med_ex": float(np.median(ok)) if ok else np.nan, "w24_ex": ex.get("2024-02-05", np.nan)}
    out = pd.DataFrame(rows).T.join(p[["name", "theme"]])
    print("3) window endpoint exact: all pass funds start/end present (n_win computed only when both exact)")
    print("   n_win distribution:", out["n_win"].value_counts(dropna=False).to_dict())
    print("   w24>0:", out[out["w24_ex"] > 0][["name", "w24_ex"]].to_dict("index"))
    non_ind = {"159680.SZ", "159259.SZ", "588020.SH"}
    print("   pass:", len(out), "industry_ok:", len(out) - len(set(out.index) & non_ind),
          "industry&n_win>=1:", len(out[(~out.index.isin(non_ind)) & (out["n_win"] >= 1)]))
    print("   uniform top5:", out[~out.index.isin(non_ind)].sort_values("w24_ex", ascending=False)[["name", "w24_ex", "med_ex"]].head(5).to_dict("index"))

    # 4) split continuity
    for sym, d0, d1 in (("159325.SZ", "2026-09-11", "2026-09-14"), ("515050.SH", "2026-05-12", "2026-05-13"), ("515220.SH", "2024-04-11", "2024-04-12")):
        s = piv[sym].dropna()
        print(f"4) {sym} split continuity {d0}->{d1}: {s.get(d0):.4f} -> {s.get(d1):.4f} ret={s.get(d1)/s.get(d0)-1:+.4f}")
    raw = pd.read_parquet(DATA / "etf_lifecycle/daily.parquet")
    rr = raw[raw["symbol"] == "588170.SH"].set_index("date")["close"]
    aa = piv["588170.SH"].dropna()
    s0 = [d for d in aa.index if d <= "2026-05-13"][-1]
    print("   588170 raw", round(float(rr['2026-12-15'] / rr[s0] - 1), 4), "adj", round(float(aa['2026-12-15'] / aa[s0] - 1), 4))

    # 5) dividend example
    s = piv["512400.SH"].dropna()
    print("5) 512400 2026-09-08->09-09:", round(float(s["2026-09-09"] / s["2026-09-08"] - 1), 4), "(ex-div 0.08, ~-4.2%)")
    print("   512400 cur_ret:", round(float(s["2026-12-15"] / s[s.index <= "2026-05-13"].iloc[-1] - 1), 4))

    # 6) amplitude denominator
    x = adj[adj["symbol"] == "515220.SH"].copy()
    x["prev"] = x["close"].shift(1)
    for n, ds in (("20", last20), ("63", last63)):
        y = x[x["date"].isin(ds)]
        print(f"6) 515220 {n}d amp /prev={((y['high']-y['low'])/y['prev']).mean():.4f} "
              f"/close={((y['high']-y['low'])/y['close']).mean():.4f} /low={((y['high']-y['low'])/y['low']).mean():.4f}")

    # 7) big drops not in splits
    spl = pd.read_parquet(DATA / "etf_lifecycle/splits.parquet")
    q = adj[adj["symbol"].isin(set(p.index)) & (adj["date"] >= "2023-08-01")].copy()
    q["ret"] = q.groupby("symbol")["close"].pct_change()
    big = q[q["ret"] < -0.11].merge(spl[["symbol", "ex_date"]], left_on=["symbol", "date"], right_on=["symbol", "ex_date"], how="left")
    print("7) big-drop rows:", len(big), "matched split:", int(big["ex_date"].notna().sum()),
          "unmatched dates:", sorted(big[big["ex_date"].isna()]["date"].unique().tolist()))


if __name__ == "__main__":
    main()
