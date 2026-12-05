"""3 核心 + 3 卫星：真实分仓，不是上界。

设计（避免同一事件两边重复持有）：
  1. 核心书：slots=k、HOLD=200，先跑；它吃到的事件就是核心的。
  2. 卫星书：slots=6-k、HOLD=20，只跑「核心没吃到的事件」。
  3. 资本按格数分：核心 k/6、卫星 (6-k)/6 —— 每一格都恰好是总权益的 1/6。
  4. 两本账权益相加 = 组合权益；ann/MDD/worst20 在合并权益上算。

这不是「上界」：每本书都受自己的格数约束，核心也会因满格漏掉事件。
参考：全 20 日（6 格）、全 200 日（6 格，修复版）。

    backend/.venv/Scripts/python.exe analysis/_diag_etf_core_satellite.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import etf_watch_account as ACC  # noqa: E402
import etf_watch_experiments as X  # noqa: E402
import etf_watch_leg2_bond as LB  # noqa: E402
import etf_watch_leg2_rule as LR  # noqa: E402
import etf_watch_portfolio as pf  # noqa: E402

OUT = Path(__file__).resolve().parent / "_diag_etf_core_satellite_result.json"


def main() -> None:
    d, mats, sessions_all, ev, _ = ACC.load_world()
    sym = mats["symbol"]
    start = max(pd.Timestamp(LR.ETF_WINDOW_START), sessions_all[0])
    start = min([t for t in sessions_all if t >= start])
    sessions = [t for t in sessions_all if t >= start]
    ev_w = ev[ev["date"] >= start].copy()
    sess_idx = pd.DatetimeIndex(sessions)
    print(f"sessions {sessions[0].date()} → {sessions[-1].date()}  events {len(ev_w)}")

    tr, _ = LB.bond_total_return()
    cal = pd.read_parquet(LR.TR_FILE).set_index("date")["close"].sort_index().index
    bond_r = tr.reindex(cal).ffill().reindex(sess_idx).ffill().pct_change()
    tgt = pd.Series(1.0, index=sess_idx)
    tgt.iloc[0] = 0.0
    cash_r = LR.cash_series(sess_idx)
    prices = X.price_frame(d, {str(s) for s in sym.stack().dropna().unique()} | {"511010.SH"})
    init = pf.INIT

    def run(slots: int, hold: int, ev_set: pd.DataFrame, init_v: float) -> dict:
        pf.SLOTS, pf.HOLD = slots, hold
        return LR.replay_joint(ev_set, sessions, prices, sym, div_r=bond_r, div_tgt=tgt,
                               cash_r=cash_r, use_div=True, start=start,
                               allow_open=False, entry_mode="close", init=init_v)

    def metrics_of(eq: pd.Series, tag: str, trades: list[dict], leg1_frac: pd.Series | None) -> dict:
        m = pf.metrics(eq, leg1_frac if leg1_frac is not None else pd.Series(1.0, index=eq.index))
        mo = eq.resample("ME").last().pct_change().dropna()
        row = dict(tag=tag, ann=m["cagr"], mdd=m["max_dd"], worst20=m["worst20"],
                   ratio=round(m["cagr"] / abs(m["max_dd"]), 3) if m["max_dd"] else None,
                   trades=len(trades),
                   sum_over_6=round(sum(t["ret"] for t in trades) / 6 * 100, 1),
                   leg1_expo=(None if leg1_frac is None else round(float(leg1_frac.mean()), 3)),
                   t_month=(round(float(mo.mean() / (mo.std(ddof=1) / np.sqrt(len(mo)))), 2)
                            if len(mo) > 6 and mo.std(ddof=1) > 0 else None),
                   yearly=m["yearly"])
        print(f"{tag:<22} ann {row['ann']:+.2%}  mdd {row['mdd']:+.2%}  worst20 {row['worst20']:+.2%}  "
              f"ratio {row['ratio']}  笔数 {row['trades']:>2}  sum/6 {row['sum_over_6']:+.1f}%  "
              f"leg1 {row['leg1_expo']}")
        return row

    rows = []
    # 参考：全 20 / 全 200
    r20 = run(6, 20, ev_w, init)
    f20 = (r20["exposure"] - r20["div_exposure"])
    rows.append(metrics_of(r20["equity"], "全 20 日（6 格）", r20["trades"], f20))
    r200 = run(6, 200, ev_w, init)
    f200 = (r200["exposure"] - r200["div_exposure"])
    rows.append(metrics_of(r200["equity"], "全 200 日（6 格）", r200["trades"], f200))

    # 分仓：k 核心 + (6-k) 卫星。资本按格数分：核心 k/6、卫星 (6-k)/6，
    # 这样每一格都恰好是总权益的 1/6（与全 20/200 日同口径），sum/6 才是精确的。
    #
    # 补集必须按**进场日**匹配：trade["entry"] 是 t+1（信号日次日），
    # 而 ev["date"] 是信号日 t。用信号日去匹配会永远匹配不上，
    # 卫星就会把核心已买的事件再买一遍（2026-12-05 首版就是这个 bug）。
    sess_pos = {t: i for i, t in enumerate(sessions)}

    def _entry_date(d) -> str | None:
        i = sess_pos.get(pd.Timestamp(d))
        if i is None or i + 1 >= len(sessions):
            return None
        return str(sessions[i + 1].date())

    for k in (1, 2, 3, 4, 5):
        core = run(k, 200, ev_w, init * k / 6)
        taken = {(t["industry"], t["entry"]) for t in core["trades"]}
        mask = ~ev_w.apply(
            lambda e: (e["industry"], _entry_date(e["date"])) in taken, axis=1)
        sat = run(6 - k, 20, ev_w[mask].copy(), init * (6 - k) / 6)
        eq = core["equity"].add(sat["equity"], fill_value=0.0)
        l1 = ((core["exposure"] - core["div_exposure"]) * core["equity"]
              + (sat["exposure"] - sat["div_exposure"]) * sat["equity"])
        frac = (l1 / eq.replace(0, np.nan)).fillna(0.0)
        trades = core["trades"] + sat["trades"]
        rows.append(metrics_of(eq, f"{k} 核心 + {6-k} 卫星", trades, frac))

    payload = dict(built_at=pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
                   source="analysis/_diag_etf_core_satellite.py",
                   window=[str(sessions[0].date()), str(sessions[-1].date())],
                   n_events=int(len(ev_w)),
                   note="核心先跑、卫星只跑核心没吃到的事件；资本按格数分（k/6 与 (6-k)/6），每格=总权益 1/6",
                   rows=rows)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    print(f"\nwrote {OUT}")


if __name__ == "__main__":
    main()
