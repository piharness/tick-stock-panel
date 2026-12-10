"""审计长文 ①②③ 三段的**事件定义**与**回本口径**。

三个问题：
  Q1 「涨4%卖」在原文里被定义成「单日收益 > 4%」，但用户的动作是「价格比成本高 4%」。
     两者是完全不同的事件。这里把三种定义并排跑，看结论是否随定义翻转。
  Q2 「回本 94.2%」是**无条件**的（任意日 → 未来 250 日摸到当日价）。对高波资产这是
     近乎恒等式。真正有信息的是**条件回本**：已经亏 20%/30% 之后，多久能回到前高。
  Q3 「86.6% vs 89.0%」的差有没有区间（按自然月聚簇）。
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

OUT = ROOT / "analysis/_audit_etf_bandit_events_result.json"


def fwd_stats(close: pd.DataFrame, event: pd.DataFrame, h: int) -> dict:
    win = close.rolling(h, min_periods=h)
    lo = win.min().shift(-h) / close - 1.0
    end = close.shift(-h) / close - 1.0
    m = event.to_numpy(bool) & lo.notna().to_numpy()
    if m.sum() < 30:
        return {"n": int(m.sum())}
    lo_, end_ = lo.to_numpy()[m], end.to_numpy()[m]
    return {"n": int(m.sum()),
            "back_down_pct": round(float((lo_ <= 0).mean()) * 100, 1),
            "med_low_pct": round(float(np.median(lo_)) * 100, 2),
            "med_end_pct": round(float(np.median(end_)) * 100, 2),
            "mean_end_pct": round(float(np.mean(end_)) * 100, 2)}


def main() -> None:
    e = load_etf()
    m = build(e)
    close, ret = m["close"], m["ret"]
    res: dict = {"_meta": {"window": f"{close.index.min().date()}~{close.index.max().date()}",
                           "symbols": int(close.shape[1])}}

    # ---------------- Q1 事件定义
    lo20 = close.rolling(20, min_periods=20).min()
    cum3 = close / close.shift(3) - 1.0
    cum5 = close / close.shift(5) - 1.0
    defs = {
        "单日>4%（原文）": ret > 0.04,
        "3日累计>4%": cum3 > 0.04,
        "5日累计>4%": cum5 > 0.04,
        "高于20日低点4%（网格口径）": (close / lo20 - 1.0) > 0.04,
        "基准：任意日": ret.notna(),
    }
    res["event_definitions"] = {
        k: {f"h{h}": fwd_stats(close, v, h) for h in (20, 40)} for k, v in defs.items()
    }

    # ---------------- Q3 back_down 差的月聚簇区间
    def prop_diff_ci(ev: pd.DataFrame, h: int = 20, seed: int = 5, n_boot: int = 2000) -> dict:
        win = close.rolling(h, min_periods=h)
        lo = win.min().shift(-h) / close - 1.0
        a = (lo <= 0).where(ev).stack().dropna()
        b = (lo <= 0).where(ret.notna()).stack().dropna()
        ma = a.groupby(a.index.get_level_values(0).to_period("M")).mean()
        mb = b.groupby(b.index.get_level_values(0).to_period("M")).mean()
        idx = ma.index.intersection(mb.index)
        d = (ma[idx] - mb[idx]).to_numpy(float)
        rng = np.random.default_rng(seed)
        bs = np.array([d[rng.integers(0, len(d), len(d))].mean() for _ in range(n_boot)])
        return {"n_months": int(len(d)), "event_pct": round(float(ma[idx].mean()) * 100, 1),
                "base_pct": round(float(mb[idx].mean()) * 100, 1),
                "diff_pp": round(float(d.mean()) * 100, 1),
                "ci95_pp": [round(float(np.percentile(bs, 2.5)) * 100, 1),
                            round(float(np.percentile(bs, 97.5)) * 100, 1)]}
    res["back_down_ci"] = {"single_day_up4": prop_diff_ci(ret > 0.04)}

    # ---------------- Q2 条件回本：已经回撤 X% 之后，未来 250 日回到前高的概率
    hi250 = close.rolling(250, min_periods=200).max()
    dd = close / hi250 - 1.0
    T = len(close)
    c = close.to_numpy(float)

    def fut_max(h: int) -> np.ndarray:
        f = np.full(close.shape, -np.inf)
        for k in range(1, h + 1):
            f[: T - k] = np.maximum(f[: T - k], c[k:])
        return f

    f250, f60 = fut_max(250), fut_max(60)
    full = np.zeros(close.shape, bool)
    full[: T - 250] = True
    ddv, hv = dd.to_numpy(float), hi250.to_numpy(float)
    buckets = [(-0.10, 0.0), (-0.20, -0.10), (-0.30, -0.20), (-0.40, -0.30), (-1.0, -0.40)]
    out = {}
    for lo, hi in buckets:
        msk = (ddv > lo) & (ddv <= hi) & full & np.isfinite(f250) & np.isfinite(hv)
        if msk.sum() < 200:
            out[f"({lo:.0%},{hi:.0%}]"] = {"n": int(msk.sum())}
            continue
        out[f"({lo:.0%},{hi:.0%}]"] = {
            "n": int(msk.sum()),
            "recover_60d_pct": round(float((f60[msk] >= hv[msk]).mean()) * 100, 1),
            "recover_250d_pct": round(float((f250[msk] >= hv[msk]).mean()) * 100, 1),
        }
    res["conditional_recovery"] = out

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
