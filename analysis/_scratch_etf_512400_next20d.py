"""512400（有色 ETF）往后 20 个交易日：同类历史位置的路径分布。

口径
----
* ETF：`data/.scratch/etf_tp/daily/512400.SH.parquet`（2017-09 起，未复权，2026-09 除息 0.08 已过）。
* 长历史：跟踪指数 000819（2012-05 起）做路径样本，512400 自身样本做交叉验证。
* 条件：状态=底部形成（指数五态机，θ=25%）、距 250 日高 ≤ −35%、自 60 日低反弹 5~13%。
  60 交易日去重，一个事件一个样本；全部用 t 日收盘对齐。
* 只描述「同类位置之后发生了什么」，不预测。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.market_lifecycle import Lifecycle  # noqa: E402

OUT = ROOT / "data" / ".scratch" / "etf_512400_20d"
OUT.mkdir(parents=True, exist_ok=True)
H = 20


def load(sym: str) -> tuple[list[str], np.ndarray, list]:
    df = pl.read_parquet(ROOT / "data" / ".scratch" / "etf_tp" / "daily" / f"{sym}.parquet").sort("date")
    df = df.with_columns(pl.col("date").cast(pl.Date))
    lc = Lifecycle(sym, df.select(["date", "close", "volume"]), 0.25, with_stats=False)
    return lc.dates, np.array(lc.close), [p.state for p in lc.points]


def load_idx() -> tuple[list[str], np.ndarray, list]:
    df = pl.read_parquet(ROOT / "data" / ".scratch" / "etf_tp" / "idx_000819.parquet").sort("date")
    df = df.with_columns(pl.col("date").cast(pl.Date))
    lc = Lifecycle("000819.SH", df, 0.25, with_stats=False)
    return lc.dates, np.array(lc.close), [p.state for p in lc.points]


def dedup(idxs: list[int], gap: int = 60) -> list[int]:
    out, last = [], -10**9
    for i in idxs:
        if i - last >= gap:
            out.append(i)
            last = i
    return out


def episodes(dates, close, states, *, use_state: bool, dd_floor: float = -0.35,
             bounce_lo: float = 0.05, bounce_hi: float = 0.13) -> list[int]:
    out = []
    for i in range(250, len(close) - H - 1):
        if use_state and states[i] != "bottom_forming":
            continue
        if close[i] / max(close[i - 250:i + 1]) - 1 > dd_floor:
            continue
        b = close[i] / min(close[i - 60:i + 1]) - 1
        if not (bounce_lo <= b <= bounce_hi):
            continue
        out.append(i)
    return dedup(out)


def paths(close: np.ndarray, idxs: list[int]) -> np.ndarray:
    return np.array([[close[i + k] / close[i] - 1 for k in range(1, H + 1)] for i in idxs])


def stats(paths_: np.ndarray) -> dict:
    end = paths_[:, -1]
    return {
        "n": int(paths_.shape[0]),
        "t5": float(np.median(paths_[:, 4])),
        "t10": float(np.median(paths_[:, 9])),
        "t20": float(np.median(end)),
        "mean20": float(end.mean()),
        "p25_20": float(np.percentile(end, 25)),
        "p75_20": float(np.percentile(end, 75)),
        "min20": float(end.min()),
        "max20": float(end.max()),
        "max_gain": float(paths_.max(axis=1).mean()),
        "max_dd": float(paths_.min(axis=1).mean()),
        "worst_dd": float(paths_.min()),
        "up_share": float((end > 0).mean()),
        "new_low_share": float((paths_.min(axis=1) < 0).mean()),
    }


dates_i, close_i, states_i = load_idx()
dates_e, close_e, states_e = load("512400.SH")

idx_eps = episodes(dates_i, close_i, states_i, use_state=True)
idx_eps_loose = episodes(dates_i, close_i, states_i, use_state=False)
etf_eps = episodes(dates_e, close_e, states_e, use_state=True)
etf_loose = episodes(dates_e, close_e, [""] * len(close_e), use_state=False)

print("512400", dates_e[-1], f"{close_e[-1]:.3f}",
      f"| 高 {max(close_e[-250:]):.3f} 距 {close_e[-1]/max(close_e[-250:])-1:+.1%}",
      f"| 低 {min(close_e[-60:]):.3f} 距 {close_e[-1]/min(close_e[-60:])-1:+.1%}")

for name, dates, close, eps in (
    ("000819 指数（严）", dates_i, close_i, idx_eps),
    ("000819 指数（松，不限状态）", dates_i, close_i, idx_eps_loose),
    ("512400 自身（严，2017+）", dates_e, close_e, etf_eps),
    ("512400 自身（松，2017+）", dates_e, close_e, etf_loose),
):
    p = paths(close, eps)
    s = stats(p)
    print(f"\n== {name}  n={s['n']}  {[dates[i] for i in eps]}")
    print(f"   中位 t+5 {s['t5']:+.1%}  t+10 {s['t10']:+.1%}  t+20 {s['t20']:+.1%}")
    print(f"   t+20 区间 {s['min20']:+.1%} ~ {s['max20']:+.1%}（p25 {s['p25_20']:+.1%} / p75 {s['p75_20']:+.1%}）")
    print(f"   20 日内平均最大浮盈 {s['max_gain']:+.1%}、平均最大回撤 {s['max_dd']:+.1%}（最深 {s['worst_dd']:+.1%}）")
    print(f"   上涨 {s['up_share']:.0%}，20 日内跌破起点 {s['new_low_share']:.0%}")
    for k, i in enumerate(eps):
        print(f"     {dates[i]}  t+20 {p[k, -1]:+.1%}  最深 {p[k].min():+.1%}  最高 {p[k].max():+.1%}")

# 无条件基线
for name, dates, close in (("000819", dates_i, close_i), ("512400", dates_e, close_e)):
    xs = [close[i + H] / close[i] - 1 for i in range(len(close) - H)]
    print(f"\n{name} 无条件 20 日：n={len(xs)} 中位 {np.median(xs):+.1%} 上涨 {np.mean(np.array(xs)>0):.0%} "
          f"p10 {np.percentile(xs,10):+.1%} p90 {np.percentile(xs,90):+.1%}")

p = paths(close_i, idx_eps)
json.dump({
    "as_of": dates_e[-1], "etf_close": float(close_e[-1]),
    "etf_high": float(max(close_e[-250:])), "etf_low": float(min(close_e[-60:])),
    "dates": [dates_i[i] for i in idx_eps],
    "paths": p.tolist(),
    "median_path": np.median(p, axis=0).tolist(),
    "p25_path": np.percentile(p, 25, axis=0).tolist(),
    "p75_path": np.percentile(p, 75, axis=0).tolist(),
    "stats": stats(p),
}, open(OUT / "result.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(f"\n写出 {OUT/'result.json'}")
