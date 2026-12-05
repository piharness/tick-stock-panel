"""账户级结论的不确定性：去一簇 jackknife + 分裂半样本。

回答的不是「策略赚多少」，是「哪个排序在统计上站得住」：
  - 点估计（全样本）
  - 去一簇：每次删掉一个事件簇，看 ann/ratio 的区间
  - 分裂半样本：把簇随机分成两半，两半各自重跑，看 A>B 的比例

为什么不用「按簇 bootstrap 重采样日期」：那会把事件搬到不相干的行情日期上，
信号条件（dd/vol）不再成立。去一簇和分裂半样本用的都是真实事件/真实价格，
只改「包含哪些簇」，是更保守、更可解释的敏感性检验。

    backend/.venv/Scripts/python.exe analysis/_diag_etf_account_uncertainty.py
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

OUT = Path(__file__).resolve().parent / "_diag_etf_account_uncertainty_result.json"
RNG = np.random.default_rng(20261205)
GAP_DAYS = 45
N_SPLITS = 20


def main() -> None:
    d, mats, sessions_all, ev, _ = ACC.load_world()
    sym = mats["symbol"]
    start = max(pd.Timestamp(LR.ETF_WINDOW_START), sessions_all[0])
    start = min([t for t in sessions_all if t >= start])
    sessions = [t for t in sessions_all if t >= start]
    ev_w = ev[ev["date"] >= start].copy().reset_index(drop=True)
    sess_idx = pd.DatetimeIndex(sessions)
    sess_pos = {t: i for i, t in enumerate(sessions)}

    tr, _ = LB.bond_total_return()
    cal = pd.read_parquet(LR.TR_FILE).set_index("date")["close"].sort_index().index
    bond_r = tr.reindex(cal).ffill().reindex(sess_idx).ffill().pct_change()
    tgt = pd.Series(1.0, index=sess_idx)
    tgt.iloc[0] = 0.0
    cash_r = LR.cash_series(sess_idx)
    prices = X.price_frame(d, {str(s) for s in sym.stack().dropna().unique()} | {"511010.SH"})

    idx, _ = etf_watch.fresh_index()
    h = idx[idx["symbol"] == "000300.SH"][["date", "close"]].copy()
    h["date"] = pd.to_datetime(h["date"])
    h = h.set_index("date").sort_index()
    h["close_adj"] = h["close"]
    prices["000300.SH"] = h
    sym_hs = sym.copy()
    sym_hs.loc[:, :] = "000300.SH"

    def _run(slots: int, hold: int, ev_set: pd.DataFrame, init: float, sym_use) -> dict:
        pf.SLOTS, pf.HOLD = slots, hold
        return LR.replay_joint(ev_set, sessions, prices, sym_use, div_r=bond_r, div_tgt=tgt,
                               cash_r=cash_r, use_div=True, start=start,
                               allow_open=False, entry_mode="close", init=init)

    def _metrics(eq: pd.Series) -> dict:
        m = pf.metrics(eq, pd.Series(1.0, index=eq.index))
        return dict(ann=m["cagr"], mdd=m["max_dd"], worst20=m["worst20"],
                    ratio=round(m["cagr"] / abs(m["max_dd"]), 3) if m["max_dd"] else None)

    def _entry_date(t) -> str | None:
        i = sess_pos.get(pd.Timestamp(t))
        return None if i is None or i + 1 >= len(sessions) else str(sessions[i + 1].date())

    def _mix(ev_set: pd.DataFrame, k: int, init: float) -> pd.Series:
        core = _run(k, 200, ev_set, init * k / 6, sym)
        taken = {(t["industry"], t["entry"]) for t in core["trades"]}
        mask = ~ev_set.apply(
            lambda e: (e["industry"], _entry_date(e["date"])) in taken, axis=1)
        sat = _run(6 - k, 20, ev_set[mask].copy(), init * (6 - k) / 6, sym)
        return core["equity"].add(sat["equity"], fill_value=0.0)

    def run_config(cfg: str, ev_set: pd.DataFrame, init: float) -> dict:
        if cfg == "all20":
            m = _metrics(_run(6, 20, ev_set, init, sym)["equity"])
        elif cfg == "all200":
            m = _metrics(_run(6, 200, ev_set, init, sym)["equity"])
        elif cfg == "hs300":
            m = _metrics(_run(6, 20, ev_set, init, sym_hs)["equity"])
        elif cfg == "1+5":
            m = _metrics(_mix(ev_set, 1, init))
        elif cfg == "3+3":
            m = _metrics(_mix(ev_set, 3, init))
        else:
            raise ValueError(cfg)
        return m

    cfgs = ["all20", "all200", "1+5", "3+3", "hs300"]
    print(f"events {len(ev_w)}  sessions {sessions[0].date()} → {sessions[-1].date()}")

    # 簇：事件日期排序，间隔 > GAP_DAYS 开新簇
    dates = sorted(pd.to_datetime(ev_w["date"]).unique())
    clusters, cur = [], [dates[0]]
    for a, b in zip(dates, dates[1:]):
        if (b - a).days > GAP_DAYS:
            clusters.append(cur)
            cur = [b]
        else:
            cur.append(b)
    clusters.append(cur)
    cl_of = {}
    for ci, ds in enumerate(clusters):
        for d0 in ds:
            cl_of[pd.Timestamp(d0)] = ci
    ev_w["cluster"] = [cl_of[pd.Timestamp(x)] for x in ev_w["date"]]
    sizes = ev_w.groupby("cluster").size().to_dict()
    print(f"clusters {len(clusters)}：",
          [f"{int(sizes.get(i, 0))}事件 {ds[0].date()}" for i, ds in enumerate(clusters)])

    # 点估计
    point = {c: run_config(c, ev_w, pf.INIT) for c in cfgs}
    print("\n== 点估计（全样本）==")
    for c, m in point.items():
        print(f"  {c:<7} ann {m['ann']:+.2%}  mdd {m['mdd']:+.2%}  worst20 {m['worst20']:+.2%}  ratio {m['ratio']}")

    # 去一簇
    jack = {c: [] for c in cfgs}
    for ci in range(len(clusters)):
        sub = ev_w[ev_w["cluster"] != ci].copy()
        for c in cfgs:
            jack[c].append(run_config(c, sub, pf.INIT))
    print("\n== 去一簇 jackknife ==")
    for c in cfgs:
        anns = [x["ann"] for x in jack[c]]
        rats = [x["ratio"] for x in jack[c]]
        print(f"  {c:<7} ann [{min(anns):+.2%}, {max(anns):+.2%}]  "
              f"ratio [{min(rats):.3f}, {max(rats):.3f}]")

    # 分裂半样本
    recs = []
    for s in range(N_SPLITS):
        order = RNG.permutation(len(clusters))
        half = {int(ci): ("A" if pos < len(clusters) / 2 else "B")
                for pos, ci in enumerate(order)}
        ev_w["_half"] = [half[int(c)] for c in ev_w["cluster"]]
        for htag in ("A", "B"):
            sub = ev_w[ev_w["_half"] == htag].drop(columns="_half").copy()
            for c in cfgs:
                m = run_config(c, sub, pf.INIT)
                recs.append(dict(split=s, half=htag, cfg=c, ann=m["ann"], ratio=m["ratio"],
                                 mdd=m["mdd"], worst20=m["worst20"]))
    df = pd.DataFrame(recs)

    pairs = [("all20", "all200"), ("all20", "3+3"), ("all20", "1+5"),
             ("1+5", "3+3"), ("all20", "hs300")]
    print("\n== 分裂半样本（%d splits × 2 halves）==" % N_SPLITS)
    pair_rows = []
    for a, b in pairs:
        row = dict(a=a, b=b)
        for metric in ("ratio", "mdd", "worst20"):
            pa = df[df.cfg == a].set_index(["split", "half"])[metric]
            pb = df[df.cfg == b].set_index(["split", "half"])[metric]
            joined = pd.concat([pa.rename("a"), pb.rename("b")], axis=1).dropna()
            row[f"p_{metric}"] = round(float((joined["a"] > joined["b"]).mean()), 3)
            row[f"d_{metric}"] = round(float((joined["a"] - joined["b"]).median()), 4)
        pair_rows.append(row)
        print(f"  {a:>6} > {b:<6}  ratio P={row['p_ratio']:.0%} (差 {row['d_ratio']:+.3f})  "
              f"MDD P={row['p_mdd']:.0%} (差 {row['d_mdd']:+.4f})  "
              f"worst20 P={row['p_worst20']:.0%} (差 {row['d_worst20']:+.4f})")

    payload = dict(built_at=pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
                   source="analysis/_diag_etf_account_uncertainty.py",
                   window=[str(sessions[0].date()), str(sessions[-1].date())],
                   n_events=int(len(ev_w)), gap_days=GAP_DAYS, n_splits=N_SPLITS,
                   clusters=[dict(events=int(sizes.get(i, 0)), first=str(ds[0].date()))
                             for i, ds in enumerate(clusters)],
                   point=point,
                   jackknife={c: dict(ann_min=min(x["ann"] for x in jack[c]),
                                      ann_max=max(x["ann"] for x in jack[c]),
                                      ratio_min=min(x["ratio"] for x in jack[c]),
                                      ratio_max=max(x["ratio"] for x in jack[c])) for c in cfgs},
                   split_half=pair_rows,
                   note="去一簇/分裂半样本只改『包含哪些簇』，不改事件日期与价格；衡量的是结论对簇组成的敏感性")
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    print(f"\nwrote {OUT}")


if __name__ == "__main__":
    main()
