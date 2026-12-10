"""审计 `_diag_etf_pair_grid.py --step 2` 的三个读数：

  1. 「置换 σ 与真实 σ 差 7bp/年」有没有置信区间？（原文把它当点测量用）
  2. 「交易次数从每年几十次降到 0.3 次」的分母是什么？（两种分母各算一遍）
  3. 「摩擦才是亏损主因」有没有被设计覆盖？（补 cost=0 臂）

`_grid_episode_c` 是原文 `_grid_episode` 的逐字拷贝，只加了一个成交计数 `ntr`，
并用 ann/breach 与原文对齐来验证拷贝等价。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _diag_etf_pair_grid as G  # noqa: E402

OUT = ROOT / "analysis/_audit_etf_pair_grid_step2_result.json"


def _grid_episode_c(px, sig, mode, k, cost_bp, band_mult=None, ep_max=G.EP_MAX):
    n = len(px)
    val = np.full(n, 1.0)
    global EXP
    cash, shares = 1.0, 0.0
    eps = []
    i = 0
    cur_j = 0
    base = np.nan
    d = np.nan
    L = G.LADDER
    tr = G.TRANCHE
    ep_start = 0
    ep_v0 = 1.0
    open_ep = False
    ntr = 0
    while i < n:
        p = px[i]
        if not np.isfinite(p) or p <= 0:
            val[i] = cash + shares * (p if np.isfinite(p) else 0.0)
            i += 1
            continue
        if not open_ep:
            s = sig[i]
            if not np.isfinite(s) or s <= 0:
                val[i] = cash + shares * p
                i += 1
                continue
            base = p
            d = k * s if mode == "vol" else k
            if not np.isfinite(d) or d <= 0.0005:
                val[i] = cash + shares * p
                i += 1
                continue
            if band_mult is None:
                L, tr = G.LADDER, G.TRANCHE
            else:
                L = int(max(3, min(40, round(band_mult * s * np.sqrt(ep_max) / d))))
                tr = 0.5 / L
            cur_j = 0
            v_now = cash + shares * p
            shares, cash = 0.5 * v_now / base, 0.5 * v_now
            ep_start = i
            ep_v0 = v_now
            open_ep = True
            val[i] = cash + shares * p
            i += 1
            continue
        j_new = cur_j
        while j_new > -L and p <= base * np.exp((j_new - 1) * d):
            j_new -= 1
        while j_new < L and p >= base * np.exp((j_new + 1) * d):
            j_new += 1
        for j in range(cur_j - 1, j_new - 1, -1):
            price = base * np.exp(j * d)
            shares += tr / price
            cash -= tr
            cash -= cost_bp / 2e4 * tr
            ntr += 1
        for j in range(cur_j + 1, j_new + 1):
            price = base * np.exp(j * d)
            shares -= tr / price
            cash += tr
            cash -= cost_bp / 2e4 * tr
            ntr += 1
        cur_j = j_new
        val[i] = cash + shares * p
        EXP.append(shares * p / val[i] if val[i] > 0 else np.nan)
        breach = cur_j <= -L or cur_j >= L
        timeout = (i - ep_start) >= ep_max
        if breach or timeout:
            static = 0.5 * (p / base) + 0.5
            grid_r = float(val[i] / ep_v0)
            eps.append({"base_i": ep_start, "end_i": i, "days": i - ep_start,
                        "breach": bool(breach), "breach_dir": int(np.sign(cur_j)) if breach else 0,
                        "grid_val": round(grid_r, 6), "static_val": round(float(static), 6),
                        "excess": float(grid_r - static), "base": float(base), "d": float(d),
                        "L": int(L), "ntr": ntr})
            ntr = 0
            open_ep = False
        i += 1
    if open_ep:
        p = px[n - 1]
        static = 0.5 * (p / base) + 0.5
        grid_r = float((cash + shares * p) / ep_v0)
        eps.append({"base_i": ep_start, "end_i": n - 1, "days": n - 1 - ep_start,
                    "breach": False, "breach_dir": 0, "grid_val": round(grid_r, 6),
                    "static_val": round(float(static), 6), "excess": float(grid_r - static),
                    "base": float(base), "d": float(d), "L": int(L), "ntr": ntr})
    return val, eps


def run(x, mode, k, band_mult=None, cost_bp=G.COST_RT_BP, permute=False, seed=11):
    global EXP
    EXP = []
    rng = np.random.default_rng(seed)
    vals, eps_all = {}, []
    for _, g in x.groupby("symbol", sort=False):
        g = g.dropna(subset=["close_adj", "vol20"])
        if len(g) < G.MINP + 30:
            continue
        px = g["close_adj"].to_numpy(float)
        sig = g["vol20"].to_numpy(float)
        if permute:
            ok = np.isfinite(sig)
            perm = sig.copy()
            perm[ok] = rng.permutation(sig[ok])
            sig = perm
        val, eps = _grid_episode_c(px, sig, mode, k, cost_bp, band_mult)
        sym = g["symbol"].iloc[0]
        vals[sym] = (g["date"].to_numpy(), val)
        for e in eps:
            e["symbol"] = sym
        eps_all.extend(eps)
    n_sym = int(x["symbol"].nunique())
    raw = pd.concat([pd.DataFrame({"date": dt, "symbol": s, "val": v}) for s, (dt, v) in vals.items()],
                    ignore_index=True)
    piv = raw.pivot_table(index="date", columns="symbol", values="val")
    d = piv.fillna(1.0).mean(axis=1).sort_index()
    ret = d.pct_change().fillna(0.0)
    ann = float(d.iloc[-1] ** (252 / max(len(d), 1)) - 1) if d.iloc[-1] > 0 else float("nan")
    ep = pd.DataFrame(eps_all)
    years = len(d) / 252
    return {
        "n_ep": int(len(ep)), "breach": round(float(ep["breach"].mean()), 3),
        "mean_days": round(float(ep["days"].mean()), 1),
        "ann": round(ann, 4), "cum": round(float(d.iloc[-1] - 1), 4),
        "trades_total": int(ep["ntr"].sum()),
        "trades_per_symbol_year": round(float(ep["ntr"].sum()) / n_sym / years, 2),
        "episodes_per_symbol_year": round(float(len(ep)) / n_sym / years, 2),
        "avg_exposure_pct": round(float(np.nanmean(EXP)), 1),
        "ret": ret,
    }


def main() -> None:
    d = G.load_panel(0.0)
    x = G.add_series(d, include_self=False)
    x = G.detrend(x)
    x["volpct"] = x.groupby("date")["vol20"].rank(pct=True)
    med_sig = float(x.loc[x["vol20"] > 0, "vol20"].median())
    k2 = 0.02 / med_sig
    print(f"panel {x.symbol.nunique()} symbols, k2={k2:.4f}", flush=True)

    arms = {}
    specs = {
        "F_fix": ("fix", 0.020, None, G.COST_RT_BP, False),
        "F_fix_cost0": ("fix", 0.020, None, 0.0, False),
        "V_both": ("vol", k2, 2.0, G.COST_RT_BP, False),
        "V_perm": ("vol", k2, 2.0, G.COST_RT_BP, True),
        "V_both_b3": ("vol", k2, 3.0, G.COST_RT_BP, False),
        "V_both_b3_cost0": ("vol", k2, 3.0, 0.0, False),
    }
    rets = {}
    for name, (mode, k, bm, cost, perm) in specs.items():
        out = run(x, mode, k, bm, cost, perm)
        rets[name] = out.pop("ret")
        arms[name] = out
        print(name, {kk: vv for kk, vv in out.items()}, flush=True)

    # 两臂之差的月度块 bootstrap
    def diff_ci(a: str, b: str) -> dict:
        ra, rb = rets[a], rets[b]
        idx = ra.index.intersection(rb.index)
        dd = (ra[idx] - rb[idx])
        m = (1 + dd).groupby(dd.index.to_period("M")).prod() - 1
        v = m.to_numpy(float)
        rng = np.random.default_rng(3)
        bs = np.array([(1 + v[rng.integers(0, len(v), len(v))]).prod() ** (12 / len(v)) - 1
                       for _ in range(2000)])
        return {"ann_diff_pp": round(float(((1 + v).prod() ** (12 / len(v)) - 1) * 100), 2),
                "ci95_pp": [round(float(np.percentile(bs, 2.5)) * 100, 2),
                            round(float(np.percentile(bs, 97.5)) * 100, 2)],
                "n_months": int(len(v)),
                "corr_daily": round(float(ra[idx].corr(rb[idx])), 3),
                "se_ann_diff_pp": round(float(dd.std() / np.sqrt(len(dd)) * np.sqrt(252) * 100), 2)}

    res = {"arms": arms,
           "diff": {"V_both_minus_V_perm": diff_ci("V_both", "V_perm"),
                    "V_both_b3_minus_V_both": diff_ci("V_both_b3", "V_both")},
           "cost_share": {
               "F_fix_cost_effect_ann_pp": round((arms["F_fix"]["ann"] - arms["F_fix_cost0"]["ann"]) * 100, 2),
               "V_both_b3_cost_effect_ann_pp": round((arms["V_both_b3"]["ann"] - arms["V_both_b3_cost0"]["ann"]) * 100, 2),
           }}
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k != "arms"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
