"""对自己上一轮结论的审计：补三个必须有的对照。

上一轮漏掉的三件事：
A. 「24 年 74 段 ≥20% 单边行程」**没有零分布**。随机游走同样会走出很多 20% 的锯齿，
   若符号置换的替代序列也有 ~70 段，则这条「证据」是纯描述，不能当证据。
B. θ=20% 是我选的。滞后/重画率/普查全部依赖它，必须给 θ 敏感性。
C. 12 个 VR 检验（4 标的 × 3 期限）的 p 值被当成 4 个独立确认在引用。必须做多重比较校正，
   并说明这四个指数其实是**同一个市场**、不是四份独立证据。
另外补 ρ1 / Ljung-Box，以及「漂移污染」诊断：用滚动去均值后的残差再算一次 VR。
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "regime_falsify"
SYMBOLS = ["000300.SH", "000001.SH", "000905.SH", "399006.SZ"]


def zigzag_count(px: np.ndarray, theta: float) -> int:
    n_legs = 0
    direction = 0
    hi, lo = px[0], px[0]
    for p in px[1:]:
        if p > hi:
            hi = p
        if p < lo:
            lo = p
        if direction == 0:
            if p >= lo * (1 + theta):
                direction = 1
                n_legs += 1
                hi = p
            elif p <= hi * (1 - theta):
                direction = -1
                n_legs += 1
                lo = p
        elif direction == 1:
            if p <= hi * (1 - theta):
                n_legs += 1
                direction = -1
                lo = p
        else:
            if p >= lo * (1 + theta):
                n_legs += 1
                direction = 1
                hi = p
    return n_legs


def zigzag_pivots(px: np.ndarray, theta: float) -> list[tuple[int, str, int | None]]:
    piv: list[tuple[int, str, int | None]] = []
    direction = 0
    hi_i = lo_i = 0
    hi = lo = px[0]
    for i, p in enumerate(px[1:], start=1):
        if p > hi:
            hi, hi_i = p, i
        if p < lo:
            lo, lo_i = p, i
        if direction == 0:
            if p >= lo * (1 + theta):
                direction = 1
                piv.append((lo_i, "L", i))
                hi, hi_i = p, i
            elif p <= hi * (1 - theta):
                direction = -1
                piv.append((hi_i, "H", i))
                lo, lo_i = p, i
        elif direction == 1:
            if p <= hi * (1 - theta):
                piv.append((hi_i, "H", i))
                direction = -1
                lo, lo_i = p, i
        else:
            if p >= lo * (1 + theta):
                piv.append((lo_i, "L", i))
                direction = 1
                hi, hi_i = p, i
    piv.append((hi_i if direction >= 0 else lo_i, "H" if direction >= 0 else "L", None))
    return piv


def labels(px: np.ndarray, theta: float) -> tuple[np.ndarray, np.ndarray]:
    n = len(px)
    piv = zigzag_pivots(px, theta)
    band = 0.4 * theta
    causal = np.zeros(n, dtype=int)
    ev = sorted([(c, k, px[i]) for i, k, c in piv if c is not None])
    cur, cur_px, ei = None, None, 0
    for i in range(n):
        while ei < len(ev) and ev[ei][0] == i:
            _, cur, cur_px = ev[ei]
            ei += 1
        if cur is None:
            continue
        if cur == "L":
            causal[i] = 1 if px[i] > cur_px * (1 + band) else (0 if px[i] >= cur_px * (1 - band) else -1)
        else:
            causal[i] = -1 if px[i] < cur_px * (1 - band) else (0 if px[i] <= cur_px * (1 + band) else 1)
    hind = np.zeros(n, dtype=int)
    stops = [i for i, _, _ in piv] + [n]
    for k, (i, kind, _) in enumerate(piv):
        hind[stops[k]:stops[k + 1]] = 1 if kind == "L" else -1
    return causal, hind


def chi2_sf(x: float, df: int) -> float:
    """Wilson–Hilferty 近似，够用。"""
    if x <= 0:
        return 1.0
    z = ((x / df) ** (1 / 3) - (1 - 2 / (9 * df))) / math.sqrt(2 / (9 * df))
    return 0.5 * math.erfc(z / math.sqrt(2))


def vr(px: np.ndarray, q: int) -> float:
    r = np.diff(np.log(px))
    n = len(r)
    mu = r.mean()
    var1 = float(((r - mu) ** 2).sum()) / (n - 1)
    rc = np.concatenate([[0.0], np.cumsum(r)])
    rq = rc[q:] - rc[:-q]
    m = q * (n - q + 1) * (1.0 - q / n)
    return float(((rq - q * mu) ** 2).sum()) / m / var1


def main() -> None:
    out: dict = {"leg_null": {}, "theta_sensitivity": {}, "autocorr": {}, "drift_check": {}}
    rng = np.random.default_rng(424242)
    n_surr = 300

    for sym in SYMBOLS:
        df = pd.read_parquet(IDX / f"{sym}.parquet").sort_values("date")
        px = df["close"].to_numpy(dtype=float)
        px = px[px > 0]
        r = np.diff(np.log(px))
        sign = np.sign(r)
        sign[sign == 0] = 1.0
        absr = np.abs(r)
        base = np.log(px[0])

        # A. 段数零分布
        real_legs = zigzag_count(px, 0.20)
        null_legs = np.empty(n_surr)
        for b in range(n_surr):
            rs = absr * rng.permutation(sign)
            sp = np.exp(base + np.concatenate([[0.0], np.cumsum(rs)]))
            null_legs[b] = zigzag_count(sp, 0.20)
        out["leg_null"][sym] = {
            "real_legs": int(real_legs),
            "null_mean": round(float(null_legs.mean()), 1),
            "null_p05": round(float(np.quantile(null_legs, 0.05)), 1),
            "null_p95": round(float(np.quantile(null_legs, 0.95)), 1),
            "p_value": round(float((null_legs >= real_legs).mean()), 4),
            "z": round(float((real_legs - null_legs.mean()) / max(null_legs.std(), 1e-9)), 2),
        }

        # B. θ 敏感性
        ts = {}
        for th in (0.10, 0.15, 0.20, 0.30):
            c, h = labels(px, th)
            lag = [ci - i for i, _, ci in zigzag_pivots(px, th) if ci is not None]
            ts[f"{th:.2f}"] = {
                "legs": int(zigzag_count(px, th)),
                "lag_median": round(float(np.median(lag)), 1) if lag else None,
                "revision_rate": round(float((c != h).mean()), 4),
                "up_but_down": round(float(((h == 1) & (c == -1)).mean() / max((h == 1).mean(), 1e-9)), 4),
            }
        out["theta_sensitivity"][sym] = ts

        # C. 自相关 + 漂移污染诊断
        x = r - r.mean()
        rho = [float((x[k:] @ x[:-k]) / (x @ x)) for k in range(1, 11)]
        q_stat = len(r) * (len(r) + 2) * sum(rho[k - 1] ** 2 / (len(r) - k) for k in range(1, 11))
        out["autocorr"][sym] = {
            "rho1": round(rho[0], 4),
            "rho5": round(rho[4], 4),
            "ljung_box_10": round(float(q_stat), 2),
            "p_chi2_10": round(chi2_sf(float(q_stat), 10), 5),
        }
        # 滚动 250 日均值去漂移后再算 VR：若 VR 塌回 1，说明长端超额来自「漂移本身在变」
        lp = np.log(px)
        roll = pd.Series(lp).rolling(250, center=True, min_periods=60).mean().to_numpy()
        resid = np.where(np.isfinite(roll), lp - roll, np.nan)
        resid = resid[np.isfinite(resid)]
        out["drift_check"][sym] = {
            "vr250_raw": round(vr(px, 250), 3),
            "vr250_detrended": round(vr(np.exp(resid), 250), 3) if len(resid) > 500 else None,
            "vr60_raw": round(vr(px, 60), 3),
            "vr60_detrended": round(vr(np.exp(resid), 60), 3) if len(resid) > 200 else None,
        }
        print(f"[ok] {sym}", out["leg_null"][sym], out["autocorr"][sym], out["drift_check"][sym])

    # D. Holm 校正
    prev = json.loads((OUT / "falsify2.json").read_text(encoding="utf-8"))
    tests = []
    for sym, d in prev.items():
        for q, v in d["vr_tests"].items():
            tests.append({"symbol": sym, "q": int(q), "p": v["p_value"], "vr": v["vr"]})
    tests.sort(key=lambda t: t["p"])
    m = len(tests)
    holm, still = [], True
    for i, t in enumerate(tests):
        thr = 0.05 / (m - i)
        rej = still and t["p"] <= thr
        if not rej:
            still = False
        holm.append({**t, "holm_threshold": round(thr, 5), "reject": bool(rej)})
    out["holm"] = {"m": m, "tests": holm,
                   "n_reject": int(sum(1 for t in holm if t["reject"]))}
    print(f"\nHolm: {out['holm']['n_reject']}/{m} 通过")
    for t in holm[:6]:
        print(f"  {t['symbol']} q={t['q']} p={t['p']} 阈值={t['holm_threshold']} {'✓' if t['reject'] else '✗'}")

    (OUT / "audit.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
