"""探针：把网格收窄到 ±0.5% 会怎样 —— 日频可执行版（只用收盘价成交）。

为什么不用 high/low 模拟：持有期内日振幅中位数 3.04%，0.5% 是它的 1/6，
一天价格穿过网格线十几次，日线看不到穿越顺序；用它模拟只会得到「假设每次都完美
往返」的假高收益。这里退回可执行口径：**每天收盘看一次、最多动作一次**，
完全无定序问题，也不吃日内噪声 —— 它是窄网格的下界，但至少是真的。

规则：满仓时收盘价 ≥ 上次成交价×(1+w) 卖一半；半仓时 ≤ 上次成交价×(1-w) 买回。
可来回多次，仓位在 0/50%/100% 之间切换（半仓只切一次，不做 25% 阶梯）。

用法： backend/.venv/Scripts/python.exe analysis/_probe_grid_narrow.py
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
from _probe_half_grid import HOLD, COST_ONE, load_inputs, px_of  # noqa: E402

OUT = ROOT / "analysis/_probe_grid_narrow_result.json"
WIDTHS = (0.005, 0.01, 0.015, 0.02, 0.03, 0.05)


def sim_close(win: pd.DataFrame, p0: float, w: float, cost: float = COST_ONE):
    """日频网格：回测里所有成交都发生在收盘价上。返回 (倍数, 往返次数)。"""
    units, cash, last = 1.0, 0.0, p0
    rounds = 0
    for c in win["close_adj"].to_numpy(float):
        if not np.isfinite(c):
            continue
        if units > 0.5 and c >= last * (1 + w):
            units, cash = 0.5, c * 0.5 * (1 - cost)
            last = c
        elif units < 1.0 and c <= last * (1 - w):
            units += cash / (c * (1 + cost))
            cash, last = 0.0, c
            rounds += 1
    return (units * float(win["close_adj"].iloc[-1]) + cash) / p0, rounds


def main() -> None:
    d, mat, ev = load_inputs()
    sessions = list(mat["status"].index)
    prices = px_of(d, set(mat["symbol"].stack().dropna().astype(str)))

    rows = []
    for _, r in ev.iterrows():
        sym = exp._carrier_of(r, mat["symbol"])
        px = prices.get(sym) if sym else None
        i = int(r["i"])
        if px is None or i + HOLD + 1 >= len(sessions):
            continue
        entry, exit_ = sessions[i + 1], sessions[i + 1 + HOLD]
        if entry not in px.index or exit_ not in px.index:
            continue
        p0 = float(px.at[entry, "close_adj"])
        if not np.isfinite(p0):
            continue
        win = px.reindex(sessions[i + 2: i + 2 + HOLD])
        win = win[win["close_adj"].notna()]
        if win.empty:
            continue
        rec = {"date": r["date"], "ym": r["ym"], "industry": r["industry"],
               "hold": float(px.at[exit_, "close_adj"]) / p0}
        for w in WIDTHS:
            tot, rd = sim_close(win, p0, w)
            rec[f"g{int(w*1000)}"] = tot
            rec[f"r{int(w*1000)}"] = rd
        rows.append(rec)

    x = pd.DataFrame(rows)
    out = {"meta": {"events": len(x), "months": int(x.ym.nunique()),
                    "window": f"{x.date.min().date()}→{x.date.max().date()}",
                    "cost_one_side": COST_ONE,
                    "note": "日频网格：收盘成交，一天最多一次动作"},
           "by_width": {}}
    for w in WIDTHS:
        k = f"g{int(w*1000)}"
        v = x[k]
        mom = v.groupby(x.ym).mean()
        d_m = mom - x.groupby("ym")["hold"].mean()
        out["by_width"][f"{w*100:g}%"] = {
            "level": float(v.mean()),
            "diff_bp": float((v - x["hold"]).mean() * 1e4),
            "t": float(d_m.mean() / (d_m.std(ddof=1) / np.sqrt(len(d_m))))
            if d_m.std(ddof=1) > 0 else None,
            "rounds_mean": float(x[f"r{int(w*1000)}"].mean()),
            "rounds_max": int(x[f"r{int(w*1000)}"].max()),
            "beat_hold": float((v > x["hold"]).mean()),
        }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"事件 {len(x)} / 月 {x.ym.nunique()}  纯持有均值 {x['hold'].mean():.4f}")
    print(f"{'宽度':>6} {'超额':>9} {'t':>6} {'往返/笔':>8} {'最多':>5} {'跑赢纯持有':>10}")
    for k, v in out["by_width"].items():
        print(f"{k:>6} {v['diff_bp']:>7.0f}bp {v['t']:>6.2f} "
              f"{v['rounds_mean']:>8.1f} {v['rounds_max']:>5} {v['beat_hold']*100:>9.0f}%")


if __name__ == "__main__":
    main()
