"""探针：段首 20 日持有期内加「+2% 卖一半 / -2% 买回」的网格，值不值。

回答一个问题：把「第二天收盘买入、20 日收盘卖出」改成「期内涨 2% 卖一半、
从卖价回撤 2% 再买回」，期末总资产是变多还是变少。

三个对照（缺一个就会把「降 beta」当成「择时收益」）：
- hold     满仓持有 20 日（现行规则）
- half0    恒半仓：进场即卖一半，期末不动（纯降 beta 的负控）
- grid     涨价触价卖一半，回撤买回；买不回就以半仓过期末

口径：
- 进场 t+1 收盘（与 etf_watch_experiments.exp_horizons 一致），期末 t+21 收盘。
- 触价按日线 high/low 判；同一日内两个方向都触到时无法定序，opt 版按「先卖后买」，
  cons 版视为不可判定、当日不动作 —— opt 是上界，cons 是下界。
- 现金 0 收益（20 天，保守）；成本按每次单边 6bp（卖一次 + 买回一次 = 12bp）。

用法： backend/.venv/Scripts/python.exe analysis/_probe_half_grid.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import etf_watch  # noqa: E402
import etf_watch_experiments as exp  # noqa: E402
import _diag_industry_etf_asym as core  # noqa: E402

OUT = ROOT / "analysis/_probe_half_grid_result.json"
HOLD = 20
TP = 0.02          # 涨 2% 卖一半
BACK = 0.02        # 从卖价回撤 2% 买回（版本 A）
COST_ONE = 0.0006  # 单边 6bp


def load_inputs():
    m = pd.read_parquet(ROOT / "data/etf_watch/_scan_matrix.parquet")
    m["date"] = pd.to_datetime(m["date"])
    mat = exp.daily_matrices(m)
    ev = exp.build_events(mat["status"], mat["dd"])
    d, _ = core.load()
    d["date"] = pd.to_datetime(d["date"])
    return d, mat, ev


def px_of(d: pd.DataFrame, symbols: set[str]) -> dict[str, pd.DataFrame]:
    out = {}
    sub = d[d["symbol"].isin(symbols)].copy()
    sub["open_adj"] = sub["open"] * (sub["close_adj"] / sub["close"].where(sub["close"] > 0))
    for sym, g in sub.groupby("symbol", sort=False):
        f = g.set_index("date")[["open_adj", "hi_adj", "lo_adj", "close_adj"]].sort_index()
        out[str(sym)] = f[~f.index.duplicated(keep="last")]
    return out


def simulate(win: pd.DataFrame, p0: float, back_at: float, mode: str,
             cost: float = COST_ONE, tp: float = TP):
    """返回 (期末总资产倍数, 卖出价, 买回价, 是否卖出, 是否买回)。

    back_at: 买回价相对 p0 的价位（0.98*p0 或 1.02*0.98*p0）。
    mode: opt / cons。
    """
    tp_px = p0 * (1 + tp)
    sold_px = None
    bought_px = None
    cash = 0.0
    units = 1.0
    for _, r in win.iterrows():
        hi, lo = float(r["hi_adj"]), float(r["lo_adj"])
        if not np.isfinite(hi) or not np.isfinite(lo):
            continue
        if sold_px is None:
            if hi < tp_px:
                continue
            # 同日双向（既摸到卖价又摸到买回价）：日线无法定序
            if lo <= back_at and mode == "cons":
                continue          # 保守：这天不动作（当作先跌后涨，卖单挂空）
            units, cash = 0.5, 0.5 * tp_px * (1 - cost)
            sold_px = tp_px
            if lo > back_at:
                continue          # 卖出后当日没回落，等后面
            # opt：假设同日先卖后买（上界）
            units += cash / (back_at * (1 + cost))
            cash, bought_px = 0.0, back_at
            break
        if sold_px is not None and bought_px is None and lo <= back_at:
            units += cash / (back_at * (1 + cost))
            cash, bought_px = 0.0, back_at
            break
    end_px = float(win["close_adj"].iloc[-1])
    return ((units * end_px + cash) / p0, sold_px, bought_px,
            sold_px is not None, bought_px is not None)


def main() -> None:
    d, mat, ev = load_inputs()
    sessions = list(mat["status"].index)
    pos = {t: i for i, t in enumerate(sessions)}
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
        p0 = px.at[entry, "close_adj"]
        if not np.isfinite(p0):
            continue
        # 观察窗：进场次日 → 期末（进场当日已收盘买入，不可再操作）
        win = px.reindex(sessions[i + 2: i + 2 + HOLD])
        win = win[win["close_adj"].notna()]
        if win.empty:
            continue
        end_px = float(px.at[exit_, "close_adj"])
        rec = {
            "date": r["date"], "ym": r["ym"], "industry": r["industry"], "symbol": sym,
            "hold": end_px / p0, "half0": 0.5 * end_px / p0 + 0.5,
            "mfe": float(win["hi_adj"].max()) / p0 - 1,
            "mae": float(win["lo_adj"].min()) / p0 - 1,
        }
        for tag, back_at in (("A", p0 * (1 + TP) * (1 - BACK)), ("B", p0 * (1 - BACK))):
            for mode in ("opt", "cons"):
                tot, sp, bp, sold, bought = simulate(win, p0, back_at, mode)
                rec[f"grid{tag}_{mode}"] = tot
                rec[f"sold{tag}_{mode}"] = sold
                rec[f"bought{tag}_{mode}"] = bought
        rows.append(rec)

    x = pd.DataFrame(rows)
    x["ym"] = x["date"].dt.to_period("M").astype(str)
    # 负控：没触发卖出时，网格必须等于纯持有（否则就是单位/口径错，不是策略有效）
    for tag in ("A", "B"):
        for mode in ("opt", "cons"):
            m = ~x[f"sold{tag}_{mode}"]
            if m.any():
                gap = (x.loc[m, f"grid{tag}_{mode}"] - x.loc[m, "hold"]).abs().max()
                assert gap < 1e-9, f"负控失败 {tag}/{mode}: 未触发却与 hold 差 {gap}"
    months = x.groupby("ym")[
        ["hold", "half0", "gridA_opt", "gridA_cons", "gridB_opt", "gridB_cons"]
    ].mean()
    out = {
        "meta": {
            "generated_at": pd.Timestamp.now().isoformat(timespec="seconds"),
            "events": len(x), "months": int(x.ym.nunique()),
            "window": f"{x.date.min().date()}→{x.date.max().date()}",
            "hold_days": HOLD, "tp": TP, "back": BACK,
            "note": "A=从卖价回撤2%买回; B=跌到成本-2%买回; opt=同日双向按先卖后买(上界); cons=同日双向不动作(下界)",
        },
        "levels": {c: float(x[c].mean()) for c in
                   ["hold", "half0", "gridA_opt", "gridA_cons", "gridB_opt", "gridB_cons"]},
        "monthly_mean": {c: float(months[c].mean()) for c in months.columns},
        "win_rate": {c: float((x[c] > 1).mean()) for c in
                     ["hold", "half0", "gridA_opt", "gridA_cons", "gridB_opt", "gridB_cons"]},
        "trigger": {
            "soldA": float(x["soldA_opt"].mean()),
            "boughtA": float(x.loc[x["soldA_opt"], "boughtA_opt"].mean()) if x["soldA_opt"].any() else None,
            "boughtB": float(x.loc[x["soldB_opt"], "boughtB_opt"].mean()) if x["soldB_opt"].any() else None,
        },
        "path": {
            "mfe_mean": float(x["mfe"].mean()), "mae_mean": float(x["mae"].mean()),
            "pct_mfe_ge_2": float((x["mfe"] >= TP).mean()),
            "pct_end_ge_2": float((x["hold"] - 1 >= TP).mean()),
        },
        "diff_vs_hold_bp": {
            c: float((x[c] - x["hold"]).mean() * 1e4) for c in
            ["half0", "gridA_opt", "gridA_cons", "gridB_opt", "gridB_cons"]
        },
        "monthly_paired_t": {
            c: float((months[c] - months["hold"]).mean() /
                     ((months[c] - months["hold"]).std(ddof=1) / np.sqrt(len(months))))
            if (months[c] - months["hold"]).std(ddof=1) > 0 else None
            for c in months.columns if c != "hold"
        },
        "regime_split": {},
    }
    # 卖出后「买不回」与「买得回」两组的期末涨幅，说明右尾被削在哪
    for tag in ("A", "B"):
        for mode in ("opt", "cons"):
            sold = x[x[f"sold{tag}_{mode}"]]
            if sold.empty:
                continue
            g = sold.groupby(f"bought{tag}_{mode}")["hold"].agg(["size", "mean"])
            out["regime_split"][f"{tag}_{mode}"] = {
                str(k): {"n": int(v["size"]), "hold_mean": float(v["mean"])} for k, v in g.iterrows()
            }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
