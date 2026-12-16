# -*- coding: utf-8 -*-
"""2026-12-16 假设6个月到底部：板块/行业 ETF 抗跌 × 日均振幅≥2% × 日均成交额>1亿。

数据：
  data/instruments_etf/instruments_etf.parquet       ETF 名单
  data/etf_lifecycle/daily_adj.parquet               前复权日K（load_adjusted 校验重建）
  data/kline_etf_enriched/date=*/part.parquet        官方成交额 amount（2025-11-04 起）
  data/index_history/000001.SH.parquet               上证周期（25% ZigZag 轮次）
口径：
  - 行业/主题 ETF：etf_theme_core.load_meta category == "sector"（剔除宽基/债/货币/商品/跨境）
  - 流动性/振幅：近 63 个交易日（与 etf_theme_core.WINDOW 一致）均值；振幅=(high-low)/prev_close
  - 抗跌：历史"6个月到底部"窗口（上证 25% ZigZag 周期低点前 126 个交易日）相对上证超额，
          辅以 2021-09→2024-02 全熊段、2026-05-13→2026-12-15 当前下跌段、近3年下跌日捕获率
  - 排序：用 2023-08-03→2024-02-05 这一所有 54 只共有窗口（w24_ex）统一排序；med_ex（可用窗口中位）
          只作参考——49 只只有 1 个窗口、5 只有 2 个窗口，直接按 med_ex 排序会把 2019 窗口好的基金抬高
已知口径限制（2026-12-16 审计）：
  - daily_adj 只还原份额拆分（etf_adjust.py），不还原 ETF 现金分红；收益为价格收益，高分红行业被低估约 3-5%/年；
    已知 512400 于 2026-09-09 除息 0.08 元（约 -4.2%），其当前段 -40.0% 含该除息。
  - 项目 category_of 把 159680（中证1000增强）、159259（成长）、588020（科创成长）归为 sector，本文显式剔除；
    "红利/银行"按项目口径保留在行业/主题池。
  - 股票池为当前 instruments_etf（存续 ETF），有存活偏差；历史窗口锚定已确认的周期低点（事后视角）。
运行：backend/.venv/Scripts/python.exe analysis/_diag_etf_bear_resilience_20261216.py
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
from app.services.etf_theme_core import MIN_AMOUNT, WINDOW, load_meta
from app.services.market_lifecycle import Lifecycle

DATA = ROOT / "data"
WINDOW_DAYS = 126  # 约 6 个月


def main():
    meta = load_meta(DATA).to_pandas()
    adj = load_adjusted(DATA).to_pandas()
    adj = adj[adj["symbol"].isin(set(meta["symbol"]))].sort_values(["symbol", "date"]).reset_index(drop=True)
    adj["amp"] = (adj["high"] - adj["low"]) / adj.groupby("symbol")["close"].shift(1)

    sse = pl.read_parquet(DATA / "index_history/000001.SH.parquet")
    lc = Lifecycle("000001.SH", sse, threshold=0.25)
    sse_dates = lc.dates
    sse_close = pd.Series(lc.close, index=sse_dates)

    # ---- 近 63 日成交额（官方 amount）与振幅 ----
    files = sorted(glob.glob(str(DATA / "kline_etf_enriched/date=*/part.parquet")))
    recent = files[-(120 + 5):]
    enr = pl.concat([pl.read_parquet(f, columns=["symbol", "date", "amount"]) for f in recent]).to_pandas()
    enr["date"] = enr["date"].astype(str).str[:10]
    enr_dates = sorted(enr["date"].unique())[-120:]
    enr_all = enr[enr["date"].isin(set(enr_dates))]
    enr63 = enr_all[enr_all["date"].isin(set(enr_dates[-WINDOW:]))]
    amt63 = enr63.groupby("symbol")["amount"].mean()
    amt20 = enr_all[enr_all["date"].isin(set(enr_dates[-20:]))].groupby("symbol")["amount"].mean()
    ad63 = enr63.groupby("symbol")["date"].nunique()

    def amp_mean(n):
        ds = set(sse_dates[-n:])
        return adj[adj["date"].isin(ds)].groupby("symbol")["amp"].mean()

    amp63, amp20, amp120 = amp_mean(63), amp_mean(20), amp_mean(120)

    base = meta[meta["category"] == "sector"].set_index("symbol")
    base = base.join(amp63.rename("amp63")).join(amp20.rename("amp20")).join(amp120.rename("amp120"))
    base = base.join(amt63.rename("amt63")).join(amt20.rename("amt20")).join(ad63.rename("ad63"))
    base = base.join(enr_all.groupby("symbol")["amount"].mean().rename("amt120"))
    piv = adj[adj["symbol"].isin(set(base.index))].pivot(index="date", columns="symbol", values="close")

    def ret(sym, d0, d1):
        if sym not in piv.columns:
            return np.nan
        s = piv[sym].dropna()
        if len(s) == 0 or s.index[0] > d0:
            return np.nan
        a, b = s[s.index <= d0], s[s.index <= d1]
        if len(a) == 0 or len(b) == 0:
            return np.nan
        return float(b.iloc[-1] / a.iloc[-1] - 1)

    # ---- 6个月到底部窗口：周期低点前 126 个交易日 ----
    lows = [c.dn.end.date for c in lc.cycles if c.dn.end is not None and c.dn.end.date >= "2008-01-01"]
    windows = []
    for low in lows:
        i = sse_dates.index(low)
        start = sse_dates[i - (WINDOW_DAYS - 1)]
        windows.append((start, low, float(sse_close[low] / sse_close[start] - 1)))

    rows = []
    for sym in base.index:
        rec = {"symbol": sym}
        for start, low, sr in windows:
            r = ret(sym, start, low)
            rec[f"ex_{low}"] = (r - sr) if np.isfinite(r) else np.nan
        vals = [rec[f"ex_{low}"] for _, low, _ in windows]
        ok = [v for v in vals if np.isfinite(v)]
        rec["n_win"] = len(ok)
        rec["med_ex"] = float(np.median(ok)) if ok else np.nan
        rec["worst_ex"] = min(ok) if ok else np.nan
        rec["hit"] = float(np.mean([v > 0 for v in ok])) if ok else np.nan
        for name, d0, d1 in (("bear21_ex", "2021-09-13", "2024-02-05"), ("cur_ex", "2026-05-13", "2026-12-15")):
            r, s = ret(sym, d0, d1), float(sse_close[d1] / sse_close[d0] - 1)
            rec[name] = (r - s) if np.isfinite(r) else np.nan
        rec["cur_ret"] = ret(sym, "2026-05-13", "2026-12-15")
        rows.append(rec)
    out = base.join(pd.DataFrame(rows).set_index("symbol"))
    out = out.loc[:, ~out.columns.duplicated()]

    # 近3年下跌日捕获率 & beta
    mets = {}
    for sym in out.index:
        if sym not in piv.columns:
            continue
        s = piv[sym].dropna()
        re_ = s.pct_change()
        rs_ = sse_close.reindex(s.index).pct_change()
        mask = (s.index >= "2023-12-15") & rs_.notna() & re_.notna()
        if mask.sum() >= 250:
            dn = mask & (rs_ < 0)
            if dn.sum() >= 50 and rs_[dn].mean() != 0:
                mets.setdefault(sym, {})["dn_cap_3y"] = float(re_[dn].mean() / rs_[dn].mean())
            mets.setdefault(sym, {})["beta_3y"] = float(np.cov(re_[mask], rs_[mask])[0, 1] / np.var(rs_[mask]))
    out = out.join(pd.DataFrame(mets).T)

    out["pass"] = (
        (out["amp63"] >= 0.02) & (out["amt63"] > MIN_AMOUNT) & (out["ad63"] >= 60)
        & out["amp63"].notna() & out["amt63"].notna()
    )
    # 2024-02-05 窗口是 54 只 pass&n_win>=1 全部可用的公共窗口 → 统一排序口径
    out["w24_ex"] = out["ex_2024-02-05"]
    # 项目 category_of 把 3 只宽基/风格增强误归 sector；用户问的是"板块和行业" → 显式剔除
    NON_INDUSTRY = {"159680.SZ", "159259.SZ", "588020.SH"}  # 中证1000增强、成长、科创成长
    out["industry_ok"] = out["pass"] & ~out.index.isin(NON_INDUSTRY)

    cols = ["name", "theme", "amp63", "amt63", "amp20", "amt20", "amp120", "amt120", "ad63",
            "n_win", "w24_ex", "med_ex", "worst_ex", "hit", "bear21_ex", "cur_ret", "cur_ex",
            "dn_cap_3y", "beta_3y", "pass", "industry_ok"]
    out[cols].to_csv(ROOT / "reports/2026-12-16_抗跌ETF筛选结果.csv", encoding="utf-8-sig")

    p = out[out["industry_ok"]].sort_values("w24_ex", ascending=False)
    print("windows (start, low, SSE return):")
    for start, low, sr in windows:
        print(f"  {start} -> {low}  SSE {sr:+.3f}")
    print(f"\nsector ETFs={len(base)}  pass(project category)={int(out['pass'].sum())}  "
          f"pass&industry={int(out['industry_ok'].sum())}  "
          f"pass&industry&n_win>=1={int((out['industry_ok'] & (out['n_win'] >= 1)).sum())}")
    print("pass&industry n_win distribution:", p["n_win"].value_counts(dropna=False).to_dict())
    print("\n=== pass & industry & n_win>=1, sorted by w24_ex (uniform 2023-08-03→2024-02-05 window) ===")
    print(p[p["n_win"] >= 1][["name", "theme", "amp63", "amt63", "amp20", "amt120", "n_win", "w24_ex", "med_ex",
                               "bear21_ex", "cur_ret", "cur_ex", "dn_cap_3y", "beta_3y"]].head(20).to_string(formatters={
        "amp63": "{:.4f}".format, "amp20": "{:.4f}".format, "amp120": "{:.4f}".format,
        "amt63": "{:.2e}".format, "w24_ex": "{:+.3f}".format, "med_ex": "{:+.3f}".format,
        "bear21_ex": "{:+.3f}".format, "cur_ret": "{:+.3f}".format, "cur_ex": "{:+.3f}".format,
        "dn_cap_3y": "{:.2f}".format, "beta_3y": "{:.2f}".format,
    }))
    print("\n=== pass & industry & n_win==0 (no 6m-to-bottom window; newest listings) count =",
          int((p["n_win"] == 0).sum()))
    print(p[p["n_win"] == 0].sort_values("amt63", ascending=False)[
        ["name", "theme", "amp63", "amt63", "cur_ret", "dn_cap_3y", "beta_3y"]].head(15).to_string(formatters={
            "amp63": "{:.4f}".format, "amt63": "{:.2e}".format, "cur_ret": "{:+.3f}".format,
            "dn_cap_3y": "{:.2f}".format, "beta_3y": "{:.2f}".format}))
    print("\n=== historically defensive, failing filter (top 15 by w24_ex; all sector ETFs, incl. style) ===")
    nf = out[(~out["pass"]) & out["w24_ex"].notna()].sort_values("w24_ex", ascending=False)
    print(nf[["name", "theme", "amp63", "amt63", "w24_ex", "med_ex", "bear21_ex", "cur_ret", "dn_cap_3y"]].head(15).to_string(formatters={
        "amp63": "{:.4f}".format, "amt63": "{:.2e}".format, "w24_ex": "{:+.3f}".format,
        "med_ex": "{:+.3f}".format, "bear21_ex": "{:+.3f}".format, "cur_ret": "{:+.3f}".format,
        "dn_cap_3y": "{:.2f}".format}))
    print("\n=== coal/energy/oil themes (all, pass or not) ===")
    print(out[out["theme"].str.contains("煤炭|能源|石油")].sort_values("w24_ex", ascending=False)[
        ["name", "theme", "amp63", "amt63", "amp20", "n_win", "w24_ex", "med_ex", "bear21_ex", "cur_ret", "dn_cap_3y", "pass"]
    ].to_string(formatters={
        "amp63": "{:.4f}".format, "amt63": "{:.2e}".format, "amp20": "{:.4f}".format,
        "w24_ex": "{:+.3f}".format, "med_ex": "{:+.3f}".format, "bear21_ex": "{:+.3f}".format,
        "cur_ret": "{:+.3f}".format, "dn_cap_3y": "{:.2f}".format}))


if __name__ == "__main__":
    main()
