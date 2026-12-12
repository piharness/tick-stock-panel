"""日内 48 根 5min bar 的平均绝对收益分布：三个窗口的 U 型形状对比。

输出：data/.scratch/quant_shift/bar_profile.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "quant_shift"

WINDOWS = {
    "2024Q4": ["2024-11-06", "2024-11-12", "2024-11-20", "2024-12-04", "2024-12-16"],
    "2025Q3": ["2025-07-04", "2025-07-18", "2025-08-01", "2025-08-22", "2025-09-05"],
    "2026Q3": ["2026-07-02", "2026-07-17", "2026-08-04", "2026-08-27", "2026-09-10"],
}

res = {}
for tag, days in WINDOWS.items():
    acc = []
    for d in days:
        f = ROOT / "data" / "kline_5min" / f"date={d}" / "part.parquet"
        if not f.exists():
            continue
        df = pl.read_parquet(f, columns=["symbol", "datetime", "open", "close", "amount"])
        cnt = df.group_by("symbol").len().filter(pl.col("len") == 48).select("symbol")
        df = df.join(cnt, on="symbol").sort(["symbol", "datetime"])
        N = df["symbol"].n_unique()
        O = df["open"].to_numpy().reshape(N, 48).astype(float)
        C = df["close"].to_numpy().reshape(N, 48).astype(float)
        A = df["amount"].to_numpy().reshape(N, 48).astype(float)
        r = np.diff(C, axis=1) / C[:, :-1]
        ok = np.isfinite(r).all(1) & (r.std(1) > 0)
        r, C, O, A = r[ok], C[ok], O[ok], A[ok]
        absr = np.abs(r)
        prof = absr.sum(0) / absr.sum()
        amt = A.sum(0) / A.sum()
        acc.append((prof, amt))
    if acc:
        res[tag] = {
            "absret": np.mean([a[0] for a in acc], axis=0).tolist(),
            "amount": np.mean([a[1] for a in acc], axis=0).tolist(),
            "days": len(acc),
        }
        print(tag, "days", len(acc), "first30", round(sum(res[tag]["absret"][:6]), 4),
              "last30", round(sum(res[tag]["absret"][-6:]), 4))

(OUT / "bar_profile.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
print("wrote")
