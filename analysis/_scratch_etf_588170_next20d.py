"""588170（科创半导体 ETF）往后 20 个交易日：V 型反弹后段的路径分布。

口径
----
* 588170 自身只有 13 个月（2025-11 起），且 2026-07-06 做了 1:3 份额拆分：
  这里先按拆分把 2026-07-06 之前的 close/high/low 除以 3，得到连续序列。
* 长历史用代理 000685（科创芯片，2020-01 起，与 588170 日收益相关 0.913、beta 1.1）。
* 两组样本（60 交易日去重，一轮一票）：
  A 五态=上行 且 距 250 日高 ≤ −35%（已确认底部但仍在深回撤）
  B 自 60 日低点反弹 ≥30%（与当前 +39.7% 同类）
* 只描述「同类位置之后发生了什么」，不预测。
"""
from __future__ import annotations

import glob
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.market_lifecycle import Lifecycle  # noqa: E402

OUT = ROOT / "data" / ".scratch" / "etf_512400_20d"
OUT.mkdir(parents=True, exist_ok=True)
H = 20
SPLIT_DATE = "2026-07-06"
SPLIT_K = 3.0


def load_588170() -> pd.DataFrame:
    frames = []
    for f in sorted(glob.glob(str(ROOT / "data" / "kline_etf_enriched" / "date=*" / "part.parquet"))):
        q = pl.read_parquet(f, columns=["symbol", "date", "high", "low", "close", "volume", "amount"])
        q = q.filter(pl.col("symbol") == "588170.SH")
        if q.height:
            frames.append(q)
    df = pl.concat(frames).sort("date").to_pandas()
    df["date"] = pd.to_datetime(df["date"])
    for col in ("close", "high", "low"):
        df[col] = np.where(df["date"] < SPLIT_DATE, df[col] / SPLIT_K, df[col])
    return df


def dedup(idxs: list[int], gap: int = 60) -> list[int]:
    out, last = [], -10**9
    for i in idxs:
        if i - last >= gap:
            out.append(i)
            last = i
    return out


def paths(close: np.ndarray, idxs: list[int]) -> np.ndarray:
    return np.array([[close[i + k] / close[i] - 1 for k in range(1, H + 1)] for i in idxs])


def summary(dates: list[str], close: np.ndarray, idxs: list[int]) -> dict:
    p = paths(close, idxs)
    return {
        "n": len(idxs),
        "dates": [dates[i] for i in idxs],
        "paths": p.tolist(),
        "median": np.median(p, axis=0).tolist(),
        "p25": np.percentile(p, 25, axis=0).tolist(),
        "p75": np.percentile(p, 75, axis=0).tolist(),
        "t20": np.percentile(p[:, -1], [25, 50, 75]).tolist(),
        "min": float(p[:, -1].min()),
        "max": float(p[:, -1].max()),
    }


etf = load_588170()
c_e = etf["close"].to_numpy()
d_e = [x.strftime("%Y-%m-%d") for x in etf["date"]]
hi, lo = float(c_e.max()), float(c_e[-60:].min())
print(f"588170 复权：n={len(c_e)} {d_e[0]}~{d_e[-1]} last={c_e[-1]:.3f} "
      f"高 {hi:.3f}({d_e[int(c_e.argmax())]}) {c_e[-1]/hi-1:+.1%} "
      f"低 {lo:.3f} {c_e[-1]/lo-1:+.1%} "
      f"r20={c_e[-1]/c_e[-21]-1:+.1%} r60={c_e[-1]/c_e[-61]-1:+.1%}")
am = etf["amount"].to_numpy()
print(f"成交额：12-11 {am[-1]/1e8:.1f} 亿 / 20 日均 {am[-20:].mean()/1e8:.1f} 亿 / "
      f"60 日均 {am[-60:].mean()/1e8:.1f} 亿 = {am[-20:].mean()/am[-60:].mean():.2f}×")
print(f"MA20 {np.mean(c_e[-20:]):.3f}  MA60 {np.mean(c_e[-60:]):.3f}")

plf = pl.from_pandas(etf[["date", "close", "high", "low", "volume", "amount"]]).with_columns(
    pl.col("date").cast(pl.Date))
lc_e = Lifecycle("588170.SH", plf, 0.25, with_stats=False)
print(f"自身五态 {lc_e.state.state}（{lc_e.state.label}）since {lc_e.state.since} age {lc_e.state.age_days}")

own = [c_e[i + H] / c_e[i] - 1 for i in range(len(c_e) - H)]
print(f"588170 自身无条件 20 日：n={len(own)} 中位 {np.median(own):+.1%} 上涨 {np.mean(np.array(own)>0):.0%} "
      f"p10 {np.percentile(own,10):+.1%} p90 {np.percentile(own,90):+.1%}")

idx = pl.read_parquet(ROOT / "data" / ".scratch" / "analog" / "idx" / "000685.SH.parquet").sort("date")
idx = idx.with_columns(pl.col("date").cast(pl.Date))
lc = Lifecycle("000685.SH", idx, 0.25, with_stats=False)
c, d, states = np.array(lc.close), lc.dates, [p.state for p in lc.points]
print(f"000685 {d[-1]} {c[-1]:.1f} 五态 {lc.state.state} 距高 {c[-1]/c.max()-1:+.1%} 自低 {c[-1]/c[-60:].min()-1:+.1%}")

A = dedup([i for i in range(250, len(c) - H - 1)
           if states[i] == "uptrend" and c[i] / max(c[i - 250:i + 1]) - 1 <= -0.35])
B = dedup([i for i in range(250, len(c) - H - 1)
           if c[i] / min(c[i - 60:i + 1]) - 1 >= 0.30])
for name, eps in (("A 上行+深回撤", A), ("B 反弹≥30%", B)):
    p = paths(c, eps)
    print(f"\n{name} n={len(eps)} {[d[i] for i in eps]}")
    for k, i in enumerate(eps):
        print(f"  {d[i]} t+5 {p[k,4]:+.1%} t+10 {p[k,9]:+.1%} t+20 {p[k,-1]:+.1%} "
              f"最深 {p[k].min():+.1%} 最高 {p[k].max():+.1%}")
    print(f"  中位 t+5 {np.median(p[:,4]):+.1%} t+10 {np.median(p[:,9]):+.1%} t+20 {np.median(p[:,-1]):+.1%} "
          f"| 均值 {p[:,-1].mean():+.1%} 涨 {np.mean(p[:,-1]>0):.0%} "
          f"| 区间 {p[:,-1].min():+.1%}~{p[:,-1].max():+.1%}")

json.dump(summary(d, c, B), open(OUT / "result_588170.json", "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print(f"\n写出 {OUT/'result_588170.json'}")
