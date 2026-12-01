"""探针：±0.5% 网格在这个载体上到底能不能成立 —— 先问数据分辨率和成本。

日线只有 high/low，0.5% 的价差相当于日振幅的 1/3，路径不可辨；所以这里不算收益，
只算三个能算的硬约束：
1. 日振幅分布（0.5% 往返至少需要 1% 振幅）；
2. 价格水平与最小报价单位（点差占比）；
3. 成本盈亏平衡的网格宽度。

用法： backend/.venv/Scripts/python.exe analysis/_probe_grid_width.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import etf_watch_experiments as exp  # noqa: E402
from _probe_half_grid import HOLD, load_inputs, px_of  # noqa: E402

OUT = ROOT / "analysis/_probe_grid_width_result.json"
TICK = 0.001   # A 股 ETF 最小报价单位（元）


def main() -> None:
    d, mat, ev = load_inputs()
    sessions = list(mat["status"].index)
    prices = px_of(d, set(mat["symbol"].stack().dropna().astype(str)))

    amps, levels = [], []
    for _, r in ev.iterrows():
        sym = exp._carrier_of(r, mat["symbol"])
        px = prices.get(sym) if sym else None
        i = int(r["i"])
        if px is None or i + HOLD + 1 >= len(sessions):
            continue
        entry = sessions[i + 1]
        if entry not in px.index:
            continue
        w = px.reindex(sessions[i + 2: i + 2 + HOLD])
        w = w[w["close_adj"].notna()]
        if w.empty:
            continue
        amps.append(((w["hi_adj"] - w["lo_adj"]) / w["close_adj"]).to_numpy())
        levels.append(w["close_adj"].to_numpy())

    a = np.concatenate(amps)
    p = np.concatenate(levels)

    # 盈亏平衡：半仓网格每次往返毛利 = 宽度/2，成本 = 2×单边
    # 宽度/2 > 2×单边 ⇒ 宽度 > 4×单边
    def be(side_bp: float) -> float:
        return 4 * side_bp / 1e4

    out = {
        "meta": {"events": len(amps), "days": int(len(a)),
                 "window": f"{ev.date.min().date()}→{ev.date.max().date()}"},
        "amplitude": {
            "median": float(np.median(a)), "mean": float(a.mean()),
            "p25": float(np.percentile(a, 25)), "p75": float(np.percentile(a, 75)),
            "share_ge": {f"{t*100:.1f}%": float((a >= t).mean())
                         for t in (0.005, 0.01, 0.015, 0.02, 0.03)},
        },
        "tick": {
            "price_median": float(np.median(p)),
            "tick_pct_at_median": TICK / float(np.median(p)),
            "ticks_per_0p5pct": float(np.median(p) * 0.005 / TICK),
        },
        "breakeven_width": {
            "side_3bp": be(3.0), "side_6bp": be(6.0), "side_10bp": be(10.0),
        },
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
