"""159792 未来一个月（2026-12-09 → 2027-01-09，21 个交易日）的价格区间。

这份预测**不预测方向**，只把两样东西算清楚：

  A 波动率扇形：用 159792 自己的日收益做循环块 bootstrap（块长 5，保住周内厚尾与聚集），
    **漂移取 0**——因为前几稿已经证明它的形态、回撤、MA20 都不含前瞻信息（§3–§14）。
    漂移不为 0 的版本作为对照放在输出里。
  B 历史条件分布：从全池里取「回撤落在 −67% ~ −37%」的样本（159792 现在 −51.9%），
    看它们未来 21 个交易日的实际收益分布，作为 A 的经验校准。

两者的差别就是"历史状态"值多少 pp；不把 B 直接当预测，只当修正项。
"""
from __future__ import annotations

import glob
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from analysis.etf_band_magnet import OUT, load as load_pool  # noqa: E402

SYM = "159792.SZ"
H = 21            # 交易日
NPATH = 20000
BLOCK = 5
QS = (5, 10, 25, 50, 75, 90, 95)
DD_LO, DD_HI = -0.67, -0.37


def main() -> None:
    d = pd.read_parquet(ROOT / "data" / ".scratch" / "etf_band" / "raw" / f"{SYM}.parquet")
    d = d.sort_values("date").reset_index(drop=True)
    p = d.close.to_numpy(float)
    r = np.diff(np.log(p))
    r[np.abs(r) > 0.15] = 0.0
    p0 = float(p[-1])
    mu = float(r[-250:].mean())
    sig20 = float(np.std(r[-20:]))
    sig60 = float(np.std(r[-60:]))
    sig = float(np.std(r))
    rng = np.random.default_rng(20261209)

    # ---- A 扇形（漂移 0） ----
    nb = int(np.ceil(H / BLOCK))
    st = rng.integers(0, len(r), size=(NPATH, nb))
    idx = (st[:, :, None] + np.arange(BLOCK)[None, None, :]) % len(r)
    idx = idx.reshape(NPATH, -1)[:, :H]
    cum = np.cumsum(r[idx], axis=1)
    paths0 = p0 * np.exp(cum)
    pathsd = p0 * np.exp(cum + mu * np.arange(1, H + 1))

    fan = {q: [float(np.percentile(paths0[:, h], q)) for h in range(H)] for q in QS}
    fan_d = {q: [float(np.percentile(pathsd[:, h], q)) for h in range(H)] for q in QS}

    # ---- B 历史条件分布 ----
    pool = load_pool()
    rows = []
    for sym, dd in pool.items():
        pp = dd.close.to_numpy(float)
        rr = np.diff(np.log(pp))
        rr[np.abs(rr) > 0.15] = 0.0
        dmax = pd.Series(pp).rolling(250, min_periods=60).max().to_numpy()
        draw = pp / dmax - 1
        cs = np.r_[0.0, np.cumsum(rr)]
        for t in range(250, len(pp) - H):
            if not (DD_LO <= draw[t] <= DD_HI):
                continue
            rows.append(dict(symbol=sym, date=d.date.iloc[0], fwd=np.exp(cs[t + H] - cs[t]) - 1))
    cond = pd.DataFrame(rows)
    cq = {q: float(np.percentile(cond.fwd, q)) for q in QS}
    own = []
    for t in range(250, len(p) - H):
        own.append(np.exp(np.sum(r[t:t + H])) - 1)
    oq = {q: float(np.percentile(own, q)) for q in QS}

    print(f"=== {SYM}  2026-12-08 收盘 {p0:.3f}  →  2027-01-09（{H} 个交易日）===\n")
    print(f"日波动：20 日 {sig20*100:.2f}%  60 日 {sig60*100:.2f}%  全样本 {sig*100:.2f}%")
    print(f"理论 {H} 日幅度（√H×σ）= {sig*np.sqrt(H)*100:.1f}%（20 日口径 {sig20*np.sqrt(H)*100:.1f}%）")
    print(f"近 250 日日均漂移 {mu*100:+.3f}%（{H} 日合计 {mu*H*100:+.1f}%）\n")

    print("—— A 波动率扇形（漂移 0，块长 5，20000 条）——")
    print(f"{'分位':>5} {'第21日价格':>10} {'涨跌幅':>9}   对照：带历史漂移")
    for q in QS:
        v, vd = fan[q][-1], fan_d[q][-1]
        print(f"{q:>4}% {v:>10.3f} {(v/p0-1)*100:>8.1f}%   {vd:>7.3f} ({(vd/p0-1)*100:+.1f}%)")

    print(f"\n—— B 历史条件分布（回撤 {DD_LO*100:.0f}%~{DD_HI*100:.0f}%，n={len(cond)} 个日×票）——")
    print(f"{'分位':>5} {'21日收益':>9} {'折算价格':>9}   本票无条件对照")
    for q in QS:
        print(f"{q:>4}% {cq[q]*100:>8.1f}% {p0*(1+cq[q]):>9.3f}   "
              f"{oq[q]*100:>7.1f}% → {p0*(1+oq[q]):.3f}")
    print(f"  条件中位 {np.median(cond.fwd)*100:+.1f}%  vs 无条件中位 {np.median(own)*100:+.1f}%"
          f"  ⇒ 状态值 {(np.median(cond.fwd)-np.median(own))*100:+.1f}pp")

    # 关键价位：概率
    lv = (0.430, 0.440, 0.456, 0.470, 0.480, 0.500, 0.520)
    print("\n—— 期末触及概率（A 扇形）——")
    for L in lv:
        print(f"  期末 ≤ {L:.3f}: {float((paths0[:, -1] <= L).mean())*100:5.1f}%"
              f"   ≤ {L:.3f} 路径内触及: {float((paths0.min(axis=1) <= L).mean())*100:5.1f}%")

    out = dict(p0=p0, H=H, sig20=sig20, sig60=sig60, sig=sig, mu=mu,
               fan=fan, fan_drift=fan_d, cond=cq, own=oq,
               cond_n=len(cond), cond_med=float(np.median(cond.fwd)),
               own_med=float(np.median(own)),
               p_end_below={str(L): float((paths0[:, -1] <= L).mean()) for L in lv},
               p_touch_below={str(L): float((paths0.min(axis=1) <= L).mean()) for L in lv})
    json.dump(out, open(OUT / "forecast_159792.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    pd.DataFrame(fan).to_csv(OUT / "fan_159792.csv", index=False)


if __name__ == "__main__":
    main()
