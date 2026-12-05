"""按证伪报告的审问法，把策略「修正后」重跑一遍：看结论变多少。

不改生产代码。做法是复用唯一引擎 `etf_watch_leg2_rule.replay_joint`，
只改三个被判有问题的旋钮（格数 / 持有期 / 载体），对比账户级读数。

    backend/.venv/Scripts/python.exe analysis/_diag_etf_rerun_variants.py

变体：
  V0  JB0 基准          6 格 / 20 日 / 行业 ETF / 债券腿
  V1  去掉债券腿        6 格 / 20 日 / 行业 ETF / 现金（J0）
  V2  载体换沪深300     6 格 / 20 日 / HS300 / 债券腿（检验「行业选择」增量）
  V3  一格一次下注      1 格 / 20 日 / 行业 ETF / 债券腿（检验「六格分散」是否真在分散）
  V4  200 日核心档      6 格 / 200 日 / 行业 ETF / 债券腿（检验「长期持有」）
  B   沪深300 买入持有  基准参照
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
import etf_watch_account as ACC  # noqa: E402
import etf_watch_experiments as X  # noqa: E402
import etf_watch_leg2_bond as LB  # noqa: E402
import etf_watch_leg2_rule as LR  # noqa: E402
import etf_watch_portfolio as pf  # noqa: E402

OUT = Path(__file__).resolve().parent / "_diag_etf_rerun_variants_result.json"


def main() -> None:
    d, mats, sessions_all, ev, _ = ACC.load_world()
    sym_mat = mats["symbol"]
    start = max(pd.Timestamp(LR.ETF_WINDOW_START), sessions_all[0])
    start = min([t for t in sessions_all if t >= start])
    sessions = [t for t in sessions_all if t >= start]
    ev_w = ev[ev["date"] >= start].copy()
    sess_idx = pd.DatetimeIndex(sessions)
    print(f"sessions {sessions[0].date()} → {sessions[-1].date()}  events {len(ev_w)}")

    # 诊断：引擎用 pos[industry] 做键，HOLD > 60 日冷却时会用新仓覆盖旧仓（旧仓权益被吞）。
    gaps = []
    for ind, g in ev_w.groupby("industry"):
        ds = sorted(g["date"])
        gaps += [(ind, (b - a).days) for a, b in zip(ds, ds[1:])]
    short = [x for x in gaps if x[1] < 200]
    print(f"同行业相邻事件间隔 <200 日：{len(short)}/{len(gaps)} → 200 日档会触发仓位覆盖（该变体无效）")

    tr_level, bond_meta = LB.bond_total_return()
    cal = pd.read_parquet(LR.TR_FILE).set_index("date")["close"].sort_index().index
    bond_r = tr_level.reindex(cal).ffill().reindex(sess_idx).ffill().pct_change()
    tgt = pd.Series(1.0, index=sess_idx)
    if len(tgt):
        tgt.iloc[0] = 0.0
    cash_r = LR.cash_series(sess_idx)

    prices = X.price_frame(d, {str(s) for s in sym_mat.stack().dropna().unique()} | {"511010.SH"})

    # 沪深300 作为「无行业选择」的载体：只加 close_adj（entry_mode=close 只需要它）
    idx, _ = etf_watch.fresh_index()
    h = idx[idx["symbol"] == "000300.SH"][["date", "close"]].copy()
    h["date"] = pd.to_datetime(h["date"])
    h = h.set_index("date").sort_index()
    h["close_adj"] = h["close"]
    prices["000300.SH"] = h
    sym_hs = sym_mat.copy()
    sym_hs.loc[:, :] = "000300.SH"

    def run(tag: str, slots: int, hold: int, carrier: str, use_bond: bool,
            entry_mode: str = "close") -> dict:
        pf.SLOTS, pf.HOLD = slots, hold
        sym = sym_mat if carrier == "industry" else sym_hs
        r = LR.replay_joint(ev_w, sessions, prices, sym, div_r=bond_r, div_tgt=tgt,
                            cash_r=cash_r, use_div=use_bond, start=start,
                            allow_open=False, entry_mode=entry_mode)
        m = r["metrics"]
        eq = r["equity"]
        mo = eq.resample("ME").last().pct_change().dropna()
        t_month = (float(mo.mean() / (mo.std(ddof=1) / np.sqrt(len(mo))))
                   if len(mo) > 6 and mo.std(ddof=1) > 0 else None)
        mo_eq = eq.resample("ME").last()
        mdd_monthly = float((mo_eq / mo_eq.cummax() - 1).min())
        dd = eq / eq.cummax() - 1
        row = dict(tag=tag, slots=slots, hold=hold, carrier=carrier, bond=use_bond,
                   ann=m["cagr"], mdd=m["max_dd"], mdd_monthly=round(mdd_monthly, 4),
                   mdd_date=str(dd.idxmin().date()),
                   total=m["total"], worst20=m["worst20"],
                   t_month=None if t_month is None else round(t_month, 2),
                   win_month=round(float((mo > 0).mean()), 3),
                   ratio=round(m["cagr"] / abs(m["max_dd"]), 3) if m["max_dd"] else None,
                   trades=m.get("leg1_trades"),
                   leg1_expo=round(float((r["exposure"] - r["div_exposure"]).mean()), 3),
                   days_full=int((r["exposure"] > 0.99).sum()),
                   yearly=m["yearly"],
                   worst_trades=sorted(r["trades"], key=lambda x: x["ret"])[:3],
                   all_trades=r["trades"],
                   equity=[[str(d.date()), round(float(v), 2)] for d, v in eq.items()],
                   final_equity=round(float(eq.iloc[-1]), 0))
        print(f"{tag:<26} ann {row['ann']:+.2%}  mdd {row['mdd']:+.2%}  mdd月 {row['mdd_monthly']:+.2%}  "
              f"@{row['mdd_date']}  ratio {row['ratio']}  worst20 {row['worst20']:+.2%}  "
              f"trades {row['trades']:>3}  leg1 {row['leg1_expo']:.0%}")
        print(f"{'':<26} yearly {row['yearly']}")
        return row

    rows = []
    rows.append(run("V0 JB0 基准", 6, 20, "industry", True))
    rows.append(run("V0b 开盘限价（现行执行）", 6, 20, "industry", True, entry_mode="open_limit"))
    rows.append(run("V1 去掉债券腿", 6, 20, "industry", False))
    rows.append(run("V2 载体换沪深300", 6, 20, "hs300", True))
    rows.append(run("V3 一格一次下注", 1, 20, "industry", True))
    rows.append(run("V4 200 日核心档", 6, 200, "industry", True))
    rows[-1]["valid"] = False
    rows[-1]["invalid_reason"] = ("引擎 pos[industry] 覆盖：HOLD=200 > 60 日冷却，"
                                  "同行业新事件会覆盖仍持有的旧仓，权益被吞——不是真实的 200 日收益")

    # HS300 买入持有（价格指数，不含分红）
    hs_r = h["close_adj"].reindex(sess_idx).ffill().pct_change().fillna(0)
    eq = (1 + hs_r).cumprod() * pf.INIT
    bh = pf.metrics(eq, pd.Series(1.0, index=eq.index))
    mo = eq.resample("ME").last().pct_change().dropna()
    rows.append(dict(tag="B 沪深300 买入持有", slots=None, hold=None, carrier="hs300",
                     bond=None, ann=bh["cagr"], mdd=bh["max_dd"], total=bh["total"],
                     worst20=bh["worst20"],
                     t_month=(round(float(mo.mean() / (mo.std(ddof=1) / np.sqrt(len(mo)))), 2)
                              if len(mo) > 6 and mo.std(ddof=1) > 0 else None),
                     win_month=round(float((mo > 0).mean()), 3),
                     ratio=round(bh["cagr"] / abs(bh["max_dd"]), 3) if bh["max_dd"] else None,
                     trades=None, avg_exposure=1.0,
                     final_equity=round(float(eq.iloc[-1]), 0)))
    print(f"{'B 沪深300 买入持有':<24} ann {bh['cagr']:+.2%}  mdd {bh['max_dd']:+.2%}  ratio {rows[-1]['ratio']}")

    base = rows[0]
    for r in rows[1:]:
        if r["ann"] is not None and base["ann"] is not None:
            r["d_ann_pct"] = round((r["ann"] - base["ann"]) * 100, 2)
            r["d_ratio"] = round((r["ratio"] or 0) - (base["ratio"] or 0), 3)

    # 窗口末日检验：同一个 V0，只改「回测在哪天停」。
    # allow_open=False 会跳过「到期日超出窗口」的信号 —— 于是「当前正在持有的簇」被整段排除。
    print("\n== 窗口末日检验（V0，allow_open=False）==")
    window_test = []
    pf.SLOTS, pf.HOLD = 6, 20
    for end in ("2026-11-20", "2026-11-27", "2026-12-04"):
        s2 = [t for t in sessions if t <= pd.Timestamp(end)]
        e2 = ev_w[ev_w["date"] <= pd.Timestamp(end)]
        r = LR.replay_joint(e2, s2, prices, sym_mat, div_r=bond_r, div_tgt=tgt,
                            cash_r=cash_r, use_div=True, start=start,
                            allow_open=False, entry_mode="close")
        m = r["metrics"]
        row = dict(end=end, events=int(len(e2)), trades=m.get("leg1_trades"),
                   ann=m["cagr"], mdd=m["max_dd"], worst20=m["worst20"],
                   ratio=round(m["cagr"] / abs(m["max_dd"]), 3))
        window_test.append(row)
        print(f"  止于 {end}  events {row['events']:>2}  trades {row['trades']:>2}  "
              f"ann {row['ann']:+.2%}  mdd {row['mdd']:+.2%}  worst20 {row['worst20']:+.2%}  ratio {row['ratio']}")

    payload = dict(built_at=pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
                   source="analysis/_diag_etf_rerun_variants.py",
                   window=[str(sessions[0].date()), str(sessions[-1].date())],
                   n_events=int(len(ev_w)),
                   note="同一引擎 replay_joint；只改格数/持有期/载体，entry_mode=close（研究基线）",
                   rows=rows, window_test=window_test)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    print(f"\nwrote {OUT}")


if __name__ == "__main__":
    main()
