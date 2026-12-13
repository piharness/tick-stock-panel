"""512400 与 588170 用同一套协议跑一遍，再对比。

协议（两者完全相同）
--------------------
1. ETF 自身：512400 未复权（2026-09-09 除息 0.08 在 20 日窗口之外）；
   588170 按 2026-07-06 的 1:3 份额拆分复权。
2. 样本单元：各自跟踪/代理指数（512400→000819 相关 0.988、beta 1.03；
   588170→000685 相关 0.913、beta 1.10；另用 512480 半导体 ETF 做第二代理，相关 0.688）。
3. 两组条件，60 交易日去重、一轮一票、t 日收盘对齐：
   A = 自身五态 + 距 250 日高 ≤ −35%（不加反弹条件）
   B = 自 60 日低点反弹 ≥ 30%
4. 统计未来 20 日：中位、上涨比例、区间、中位路径。
5. 用 ETF 自身历史做交叉验证。
"""
from __future__ import annotations

import glob
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.market_lifecycle import Lifecycle  # noqa: E402

H = 20


def dedup(idxs: list[int], gap: int = 60) -> list[int]:
    out, last = [], -10**9
    for i in idxs:
        if i - last >= gap:
            out.append(i)
            last = i
    return out


def stat(close: np.ndarray, idxs: list[int]) -> dict:
    p = np.array([[close[i + k] / close[i] - 1 for k in range(1, H + 1)] for i in idxs])
    return {"n": len(idxs), "med": float(np.median(p[:, -1])), "up": float(np.mean(p[:, -1] > 0)),
            "lo": float(p[:, -1].min()), "hi": float(p[:, -1].max()),
            "t5": float(np.median(p[:, 4])), "t10": float(np.median(p[:, 9])),
            "path": p}


def show(tag: str, s: dict, dates: list[str], idxs: list[int]) -> None:
    if not s["n"]:
        print(f"   {tag}: n=0")
        return
    print(f"   {tag}: n={s['n']:2d} 中位 {s['med']:+.1%} 上涨 {s['up']:.0%} "
          f"区间 {s['lo']:+.1%}~{s['hi']:+.1%} | 中位路径 t+5 {s['t5']:+.1%} t+10 {s['t10']:+.1%} "
          f"| {[dates[i] for i in idxs]}")


def proxy(sym: str, name: str, state_for_a: str) -> tuple[np.ndarray, list[str]]:
    df = pl.read_parquet(ROOT / "data" / ".scratch" / "analog" / "idx" / f"{sym}.parquet").sort("date")
    df = df.with_columns(pl.col("date").cast(pl.Date))
    lc = Lifecycle(sym, df, 0.25, with_stats=False)
    c, d, states = np.array(lc.close), lc.dates, [p.state for p in lc.points]
    dd = c[-1] / max(c[-250:]) - 1
    bo = c[-1] / min(c[-60:]) - 1
    print(f"\n== {name} {sym}  {d[-1]}  状态 {lc.state.state}  距高 {dd:+.1%}  自低 {bo:+.1%}")
    A = dedup([i for i in range(250, len(c) - H - 1)
               if states[i] == state_for_a and c[i] / max(c[i - 250:i + 1]) - 1 <= -0.35])
    B = dedup([i for i in range(250, len(c) - H - 1)
               if c[i] / min(c[i - 60:i + 1]) - 1 >= 0.30])
    show(f"A {state_for_a}+dd≤−35%", stat(c, A), d, A)
    show("B 反弹≥30%       ", stat(c, B), d, B)
    return c, d


# 512400：ETF 与跟踪指数几乎同一件事
etf = pl.read_parquet(ROOT / "data" / ".scratch" / "etf_tp" / "daily" / "512400.SH.parquet").sort("date")
c_e = etf["close"].to_numpy().astype(float)
d_e = [str(x)[:10] for x in etf["date"].to_list()]
print(f"512400 {d_e[-1]} {c_e[-1]:.3f} 距高 {c_e[-1]/max(c_e[-250:])-1:+.1%} 自低 {c_e[-1]/min(c_e[-60:])-1:+.1%}")
proxy("000819.SH", "中证有色（跟踪）", "bottom_forming")
# 512400 自身严格样本（底部形成 + dd≤−35% + 反弹 5~13%）
lc_e = Lifecycle("512400.SH", etf.with_columns(pl.col("date").cast(pl.Date)).select(["date", "close", "volume"]),
                 0.25, with_stats=False)
ce, de, se = np.array(lc_e.close), lc_e.dates, [p.state for p in lc_e.points]
strict = dedup([i for i in range(250, len(ce) - H - 1)
                if se[i] == "bottom_forming" and ce[i] / max(ce[i - 250:i + 1]) - 1 <= -0.35
                and 0.05 <= ce[i] / min(ce[i - 60:i + 1]) - 1 <= 0.13])
show("512400 自身严格   ", stat(ce, strict), de, strict)

# 588170：先复权，再用两个代理交叉
frames = []
for f in sorted(glob.glob(str(ROOT / "data" / "kline_etf_enriched" / "date=*" / "part.parquet"))):
    q = pl.read_parquet(f, columns=["symbol", "date", "close"]).filter(pl.col("symbol") == "588170.SH")
    if q.height:
        frames.append(q)
e = pl.concat(frames).sort("date").to_pandas()
e["date"] = pd.to_datetime(e["date"])
e["close"] = np.where(e["date"] < "2026-07-06", e["close"] / 3.0, e["close"])
ce2 = e["close"].to_numpy()
print(f"\n588170 {e['date'].iloc[-1].date()} {ce2[-1]:.3f} 距高 {ce2[-1]/max(ce2[-250:])-1:+.1%} "
      f"自低 {ce2[-1]/min(ce2[-60:])-1:+.1%}")
own = [ce2[i + H] / ce2[i] - 1 for i in range(len(ce2) - H)]
print(f"   自身 13 个月 20 日：中位 {np.median(own):+.1%} 上涨 {np.mean(np.array(own)>0):.0%} "
      f"p10 {np.percentile(own,10):+.1%} p90 {np.percentile(own,90):+.1%}")
proxy("000685.SH", "科创芯片（主代理）", "uptrend")
p = pl.read_parquet(ROOT / "data" / ".scratch" / "etf_tp" / "daily" / "512480.SH.parquet").sort("date")
c48 = p["close"].to_numpy().astype(float)
d48 = [str(x)[:10] for x in p["date"].to_list()]
B48 = dedup([i for i in range(250, len(c48) - H - 1) if c48[i] / min(c48[i - 60:i + 1]) - 1 >= 0.30])
print(f"\n== 512480 半导体ETF（第二代理） 近况 距高 {c48[-1]/max(c48[-250:])-1:+.1%} 自低 {c48[-1]/min(c48[-60:])-1:+.1%}")
show("B 反弹≥30%       ", stat(c48, B48), d48, B48)
