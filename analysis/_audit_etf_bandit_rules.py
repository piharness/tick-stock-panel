"""审计 `_diag_etf_bandit_rules.py` 的读数：口径、统计量与逻辑。

只做三件事：
  A. 把长文里引用的三个「硬约束」数字按两种口径各算一遍（池化 / 每只 ETF 中位）；
  B. 用「完整窗口」重算回本概率（原脚本末尾 h-1 行是截断窗口），并补盘中 high 口径；
  C. 给事件研究的关键对比配按自然月聚簇的配对 bootstrap 区间（原脚本无任何置信区间）。

样本与 `_diag_etf_bandit_rules.load_etf` 完全同源，不另建面板。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _diag_etf_bandit_rules import build, load_etf  # noqa: E402
import _diag_industry_etf_asym as core  # noqa: E402

OUT = ROOT / "analysis/_audit_etf_bandit_rules_result.json"


def main() -> None:
    e = load_etf()
    m = build(e)
    close, ret = m["close"], m["ret"]
    res: dict = {"_meta": {"window": f"{close.index.min().date()}~{close.index.max().date()}",
                           "symbols": int(close.shape[1])}}

    # ---------------- A. 三个「硬约束」数字的两种口径
    arr = ret.to_numpy(float)
    fin = np.isfinite(arr)
    std_pool = float(np.nanstd(arr[fin]))
    per_std = np.nanstd(arr, axis=0)
    sig_med = float(np.nanmedian(per_std))
    sig_p25, sig_p75 = np.nanpercentile(per_std, [25, 75])
    big = np.where(fin, np.abs(arr) > 0.02, np.nan)
    per_share = np.nanmean(big, axis=0)
    res["daily_vol"] = {
        "pooled_std_pct": round(std_pool * 100, 2),
        "median_symbol_std_pct": round(sig_med * 100, 2),
        "symbol_std_p25_p75_pct": [round(float(sig_p25) * 100, 2), round(float(sig_p75) * 100, 2)],
        "pooled_share_abs_gt2_pct": round(float(np.nanmean(big)) * 100, 1),
        "median_symbol_share_abs_gt2_pct": round(float(np.nanmedian(per_share)) * 100, 1),
        "grid_2pct_in_daily_sigma_pooled": round(0.02 / std_pool, 2),
        "grid_2pct_in_daily_sigma_median": round(0.02 / sig_med, 2),
    }

    # 10 日最大跌幅：三种定义
    dd10_hist = (close / close.rolling(10, min_periods=10).max() - 1.0).min()
    fwd10_hist = (close.shift(-10) / close - 1.0).min()
    dd10_now = (close.iloc[-1] / close.rolling(10, min_periods=10).max().iloc[-1] - 1.0)
    res["worst_10d"] = {
        "median_of_symbol_worst_10d_drawdown_pct": round(float(np.nanmedian(dd10_hist.to_numpy(float))) * 100, 2),
        "median_of_symbol_worst_fwd10_pct": round(float(np.nanmedian(fwd10_hist.to_numpy(float))) * 100, 2),
        "current_cross_section_10d_dd_median_pct": round(float(np.nanmedian(dd10_now.to_numpy(float))) * 100, 2),
    }

    # ---------------- B. 回本概率：只保留完整窗口 + 盘中 high
    c = close.to_numpy(np.float64)
    T = c.shape[0]
    rec = {}
    for h in (20, 60, 120, 250):
        fut = np.full_like(c, -np.inf)
        for k in range(1, h + 1):
            fut[: T - k] = np.maximum(fut[: T - k], c[k:])
        hit = fut >= c
        ok = np.isfinite(fut) & np.isfinite(c)
        full = np.zeros_like(c, dtype=bool)
        full[: T - h] = True
        rec[str(h)] = {
            "truncated_all_rows_pct": round(float(hit[ok].mean()) * 100, 1),
            "full_window_pct": round(float(hit[full & ok].mean()) * 100, 1),
            "n_all": int(ok.sum()),
        }
    # 盘中 high 口径：只有 close 口径是下界
    raw = pd.read_parquet(core.ETF_FILE, columns=["symbol", "date", "close", "high"])
    raw["date"] = pd.to_datetime(raw["date"])
    raw["k"] = raw["close"] / raw["close"].where(raw["close"] > 0)
    raw = raw.sort_values(["symbol", "date"], kind="mergesort")
    raw["px"] = raw.groupby("symbol", sort=False)["close"].transform(core._dejump)
    raw["hi_adj"] = raw["high"] * (raw["px"] / raw["close"].where(raw["close"] > 0))
    hi = raw.pivot(index="date", columns="symbol", values="hi_adj").reindex(index=close.index, columns=close.columns)
    hiv = hi.to_numpy(np.float64)
    for h in (20, 250):
        fut_hi = np.full_like(hiv, -np.inf)
        for k in range(1, h + 1):
            fut_hi[: T - k] = np.maximum(fut_hi[: T - k], hiv[k:])
        full = np.zeros_like(hiv, dtype=bool)
        full[: T - h] = True
        ok = full & np.isfinite(fut_hi) & np.isfinite(c)
        rec[str(h)]["intraday_high_full_window_pct"] = round(float((fut_hi[ok] >= c[ok]).mean()) * 100, 1)
    res["recovery"] = rec

    # ---------------- C. 事件对比：按自然月聚簇的配对 bootstrap
    def funcs(h: int) -> dict[str, pd.DataFrame]:
        win = close.rolling(h, min_periods=h)
        return {"lo": win.min().shift(-h) / close - 1.0,
                "hi": win.max().shift(-h) / close - 1.0,
                "end": close.shift(-h) / close - 1.0}

    def paired(ev: pd.DataFrame, h: int, stat: str, n_boot: int = 2000, seed: int = 7) -> dict:
        st = funcs(h)[stat]
        a = st.where(ev).stack().dropna()
        b = st.where(ret.notna()).stack().dropna()
        ma = a.groupby(a.index.get_level_values(0).to_period("M")).mean()
        mb = b.groupby(b.index.get_level_values(0).to_period("M")).mean()
        idx = ma.index.intersection(mb.index)
        d = (ma[idx] - mb[idx]).to_numpy(float)
        if len(d) < 6:
            return {}
        rng = np.random.default_rng(seed)
        bs = np.array([d[rng.integers(0, len(d), len(d))].mean() for _ in range(n_boot)])
        return {"n_months": int(len(d)),
                "event_pct": round(float(ma[idx].mean()) * 100, 2),
                "base_pct": round(float(mb[idx].mean()) * 100, 2),
                "diff_pct": round(float(d.mean()) * 100, 2),
                "diff_ci95_pct": [round(float(np.percentile(bs, 2.5)) * 100, 2),
                                  round(float(np.percentile(bs, 97.5)) * 100, 2)]}

    res["paired_event_minus_base"] = {
        "sell40_end": paired(ret > 0.04, 40, "end"),
        "sell40_lo": paired(ret > 0.04, 40, "lo"),
        "sell20_end": paired(ret > 0.04, 20, "end"),
        "dn5_20_end": paired(ret < -0.05, 20, "end"),
        "dn2_20_end": paired(ret < -0.02, 20, "end"),
    }

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
