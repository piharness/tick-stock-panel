"""5 分钟日内指标的日级趋势检验（Newey-West t）。

因变量：各日内结构指标
自变量：时间序号 t（每 100 个交易日）、log(amp_med) 控制波动水平、log(n) 控制股票数
输出：data/.scratch/quant_shift/intraday_trend.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "quant_shift"
recs = [json.loads(l) for l in (OUT / "intraday_5min_by_day_fixed.jsonl").read_text(encoding="utf-8").splitlines()]

KEYS = ["rho1", "kurt", "zero_share", "pl_ratio", "spike", "open30", "close30",
        "cs_corr", "pc1_resid", "pulse_rev", "r2_open30", "rho1_q1", "rho1_q5", "amp_med"]


def nw_ols(y: np.ndarray, X: np.ndarray, lag: int = 5):
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    e = y - X @ beta
    n, k = X.shape
    XtX_inv = np.linalg.inv(X.T @ X)
    S = np.zeros((k, k))
    for l in range(lag + 1):
        w = 1.0 - l / (lag + 1)
        for t in range(l, n):
            u = np.outer(X[t] * e[t], X[t - l] * e[t - l])
            S += w * (u + (u.T if l else 0))
    V = XtX_inv @ S @ XtX_inv
    se = np.sqrt(np.diag(V))
    return beta, beta / se


res = {}
for k in KEYS:
    y = np.array([r.get(k, np.nan) for r in recs], dtype=float)
    m = np.isfinite(y)
    yy = y[m]
    t = np.arange(len(y), dtype=float)[m] / 100.0
    amp = np.log(np.array([r["amp_med"] for r in recs])[m])
    ln = np.log(np.array([r["n"] for r in recs], dtype=float)[m])
    X = np.column_stack([t, amp - amp.mean(), ln - ln.mean(), np.ones(m.sum())])
    beta, tstat = nw_ols(yy, X)
    # 分期均值
    d0, d1 = recs[0]["day"], recs[len(recs) // 3]["day"]
    res[k] = {
        "n_days": int(m.sum()),
        "coef_per_100d": float(beta[0]), "t": float(tstat[0]),
        "coef_amp": float(beta[1]), "t_amp": float(tstat[1]),
        "first_year_mean": float(np.nanmean(y[:120])),
        "2026_mean": float(np.nanmean([v for v, r in zip(y, recs) if r["day"][:4] == "2026"])),
        "min": float(np.nanmin(y)), "max": float(np.nanmax(y)),
    }
    print(f"{k:>10}  coef/100d={beta[0]:+.5f}  t={tstat[0]:+.1f}   "
          f"early={res[k]['first_year_mean']:+.4f} 2026={res[k]['2026_mean']:+.4f} "
          f"[{res[k]['min']:+.3f},{res[k]['max']:+.3f}]", flush=True)

(OUT / "intraday_trend.json").write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
print("wrote")
