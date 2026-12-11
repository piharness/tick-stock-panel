"""State-conditional expectancy of the T harvest, with honest uncertainty (2026-12-11).

Fixes two weaknesses of the first pass:
  * stride=H sampling left n too small to say anything -> use all entries plus a
    moving-block bootstrap (block=40td) for the CI of the per-trade mean.
  * a single mean hides whether the tail is 2 crash episodes or a broad pattern ->
    also report the worst entries with dates, and the tail contribution share.

State definition (fixed before looking at the answer, measured on 沪深300):
    dd250 in [-32%, -12%]  &  close < MA60  &  20d vol percentile (750d) > 0.60
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "analog" / "state_expectancy_20261211.json"
COST = 0.0002
H = 20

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


def load_index(sym: str) -> pd.DataFrame:
    df = pd.read_parquet(IDX / f"{sym}.parquet")
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values("date").reset_index(drop=True)


def state_mask(bench: pd.DataFrame) -> np.ndarray:
    c = bench["close"]
    r = c.pct_change()
    dd = c / c.rolling(250, min_periods=120).max() - 1
    ma60 = c / c.rolling(60).mean() - 1
    vol = r.rolling(20).std() * np.sqrt(252)
    vp = vol.rolling(750, min_periods=250).rank(pct=True)
    return (dd.between(-0.32, -0.12) & (ma60 < 0) & (vp > 0.60)).fillna(False).values


def trades(close: np.ndarray, high: np.ndarray, mask: np.ndarray, tgt: float) -> list[tuple[int, float, int]]:
    out = []
    for i in np.flatnonzero(mask):
        if i + H >= len(close):
            continue
        b = close[i]
        hit = None
        for j in range(i + 1, i + H + 1):
            if high[j] >= b * (1 + tgt):
                hit = j - i
                break
        out.append((i, (tgt - COST) if hit else (close[i + H] / b - 1 - COST), hit or 0))
    return out


def boot_ci(x: np.ndarray, block: int = 40, n_boot: int = 2000, seed: int = 7) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    n = len(x)
    if n < block * 2:
        return float("nan"), float("nan")
    nb = int(np.ceil(n / block))
    means = np.empty(n_boot)
    for k in range(n_boot):
        starts = rng.integers(0, n - block, nb)
        sample = np.concatenate([x[s : s + block] for s in starts])[:n]
        means[k] = sample.mean()
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def summarise(ts: list[tuple[int, float, int]], dates: pd.Series, tgt: float) -> dict:
    if not ts:
        return {"n": 0}
    r = np.array([t[1] for t in ts])
    hit = np.array([t[2] > 0 for t in ts])
    lo, hi = boot_ci(r)
    tail = r[~hit]
    worst = sorted(ts, key=lambda x: x[1])[:5]
    return {
        "n": int(len(r)),
        "clear": float(hit.mean()),
        "mean": float(r.mean()),
        "ci": [lo, hi],
        "median": float(np.median(r)),
        "tail_n": int(len(tail)),
        "tail_mean": float(tail.mean()) if len(tail) else float("nan"),
        "worst": [{"date": str(dates.iloc[i].date()), "ret": round(float(v), 4)} for i, v, _ in worst],
        "add_back": float((tgt - COST) * hit.sum() + tail.sum()),
    }


def main() -> None:
    bench = load_index("000300.SH")
    sm = state_mask(bench)
    print(f"state days = {sm.sum()} / {len(sm)}  ({sm.mean():.1%})")

    out = {"state_days": int(sm.sum()), "total_days": int(len(sm)), "carriers": {}}
    for sym, name in CARRIERS.items():
        px = load_index(sym)
        m = pd.DataFrame({"date": bench["date"]}).merge(px[["date", "close", "high"]], on="date", how="left")
        cc, hh = m["close"].values, m["high"].values
        ok = ~np.isnan(cc)
        res = {}
        for lab, mask in (("state", ok & sm), ("all", ok)):
            ts = trades(np.nan_to_num(cc), np.nan_to_num(hh), mask, 0.012)
            res[lab] = summarise(ts, bench["date"], 0.012)
        out["carriers"][name] = res
        s, a = res["state"], res["all"]
        print(
            f"{name:8s} state n={s['n']:4d} clear={s['clear']:.2f} mean={s['mean']:+.2%} "
            f"[{s['ci'][0]:+.2%},{s['ci'][1]:+.2%}] tail={s['tail_mean']:+.2%} (n={s['tail_n']}) | "
            f"all mean={a['mean']:+.2%} — worst {s['worst'][0]['date']} {s['worst'][0]['ret']:+.1%}"
        )

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}")


if __name__ == "__main__":
    main()
