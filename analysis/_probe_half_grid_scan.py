"""探针：把「+X% 卖一半 / 回撤 Y% 买回」的 X 扫一遍，看 2% 是不是只是参数选错。

单点检验容易被「事后挑阈值」污染，所以这里一次给出整条曲线：
如果曲线在 2% 处显著为负、在更宽处才转正，那是参数问题；
如果全线都在 0 附近或为负，那是结构问题（右尾被剪，与 EXP-02 的止盈止损同构）。

同时给「只卖不买回」一列 —— 分离出「买回」这个动作本身的贡献。

用法： backend/.venv/Scripts/python.exe analysis/_probe_half_grid_scan.py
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
from _probe_half_grid import HOLD, COST_ONE, load_inputs, px_of, simulate  # noqa: E402

OUT = ROOT / "analysis/_probe_half_grid_scan_result.json"
TPS = (0.02, 0.03, 0.04, 0.05, 0.06, 0.08, 0.10, 0.15)
BACKS = (0.02, 0.03)


def run(x: pd.DataFrame, tp: float, back: float, mode: str) -> float:
    """给定窗口与价位，返回平均 (期末资产/初始) 与相对 hold 的差。"""
    tot = []
    for _, r in x.iterrows():
        win = r["win"]
        p0 = r["p0"]
        t, _, _, _, _ = simulate(win, p0, p0 * (1 + tp) * (1 - back), mode, tp=tp)
        tot.append(t)
    return float(np.mean(tot))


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
        rows.append({"date": r["date"], "ym": r["ym"], "industry": r["industry"],
                     "p0": p0, "win": win,
                     "hold": float(px.at[exit_, "close_adj"]) / p0})
    x = pd.DataFrame(rows)

    out = {"meta": {"events": len(x), "months": int(x.ym.nunique()),
                    "window": f"{x.date.min().date()}→{x.date.max().date()}",
                    "cost_one_side": COST_ONE},
           "grid": {}, "sell_only": {}}

    for mode in ("opt", "cons"):
        out["grid"][mode] = {}
        for tp in TPS:
            rec = {}
            for back in BACKS:
                vals = []
                for _, r in x.iterrows():
                    t, _, _, _, _ = simulate(r["win"], r["p0"], r["p0"] * (1 + tp) * (1 - back), mode, tp=tp)
                    vals.append(t)
                v = pd.Series(vals, index=x.index)
                mom = v.groupby(x.ym).mean()
                d_m = mom - x.groupby("ym")["hold"].mean()
                rec[f"back{int(back*100)}"] = {
                    "level": float(v.mean()),
                    "diff_bp": float((v - x["hold"]).mean() * 1e4),
                    "t": float(d_m.mean() / (d_m.std(ddof=1) / np.sqrt(len(d_m))))
                    if d_m.std(ddof=1) > 0 else None,
                }
            out["grid"][mode][f"tp{int(tp*100)}"] = rec

    # 只卖不买回：卖出后以半仓过期末（现金 0 收益），分离「买回」的贡献
    out["sell_only"] = {}
    for tp in TPS:
        vals = []
        for _, r in x.iterrows():
            p0, win = r["p0"], r["win"]
            tp_px = p0 * (1 + tp)
            hit = win[win["hi_adj"] >= tp_px]
            if hit.empty:
                vals.append(r["hold"])
            else:
                end_px = float(win["close_adj"].iloc[-1])
                vals.append((0.5 * end_px + 0.5 * tp_px * (1 - COST_ONE)) / p0)
        v = pd.Series(vals, index=x.index)
        mom = v.groupby(x.ym).mean()
        d_m = mom - x.groupby("ym")["hold"].mean()
        out["sell_only"][f"tp{int(tp*100)}"] = {
            "level": float(v.mean()),
            "diff_bp": float((v - x["hold"]).mean() * 1e4),
            "t": float(d_m.mean() / (d_m.std(ddof=1) / np.sqrt(len(d_m))))
            if d_m.std(ddof=1) > 0 else None,
        }

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"事件 {len(x)} / 月 {x.ym.nunique()}  纯持有均值 {x['hold'].mean():.4f}")
    print("\n== 卖一半 + 回撤买回（opt 上界 / cons 下界）==")
    print(f"{'TP':>5} {'back2 opt':>12} {'t':>6} {'back2 cons':>12} {'t':>6} {'back3 opt':>12}")
    for tp in TPS:
        g = out["grid"]["opt"][f"tp{int(tp*100)}"]["back2"]
        c = out["grid"]["cons"][f"tp{int(tp*100)}"]["back2"]
        g3 = out["grid"]["opt"][f"tp{int(tp*100)}"]["back3"]
        print(f"{tp*100:>4.0f}% {g['diff_bp']:>9.0f}bp {g['t']:>6.2f} "
              f"{c['diff_bp']:>9.0f}bp {c['t']:>6.2f} {g3['diff_bp']:>9.0f}bp")
    print("\n== 只卖一半、不买回 ==")
    for tp in TPS:
        s = out["sell_only"][f"tp{int(tp*100)}"]
        print(f"{tp*100:>4.0f}% {s['diff_bp']:>9.0f}bp  t={s['t']:>6.2f}")


if __name__ == "__main__":
    main()
