"""全 20 日 vs 3+3 的预注册对比：冻结协议 + OOS 干跑 + 前向登记。

为什么不是再跑一次全样本回测：全样本的 1+5/3+3 排序已经被 §13 的分裂半样本打回硬币。
真正能判的是「前向 ≥3 个新簇」，所以这里先把协议写死，再用 OOS 干跑当基线。

    backend/.venv/Scripts/python.exe analysis/etf_prereg_20_vs_3x3.py --init
    backend/.venv/Scripts/python.exe analysis/etf_prereg_20_vs_3x3.py --status

口径（与回测一致，不改）：
  - 6 格，每格 = 权益/6；每事件 1 只载体（成交额最大、F6 达标）；6bp/边；债券吃余量。
  - 全 20 日：6 格全部 HOLD=20。
  - 3+3：3 格 HOLD=200（核心）+ 3 格 HOLD=20（卫星），资本按 3/6 与 3/6 分；
    核心先跑，卫星只跑核心没吃到的事件（按进场日匹配）。
"""
from __future__ import annotations

import argparse
import hashlib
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

OUT = ROOT / "data" / "etf_watch" / "prereg_20_vs_3x3.json"
GAP_DAYS = 45
COST_BUDGET = 0.015          # 3+3 的年化代价上限：1.5pct
REQUIRED_CLUSTERS = 3        # 前向 ≥3 个新簇
PROTOCOL = """H1：3+3（3 核心 200 日 + 3 卫星 20 日）相对全 20 日，在相同 6 格、每事件 1 载体、
6bp/边、债券吃余量的口径下，降低尾部风险（MDD、worst20 更不负），年化代价不超过 1.5pct。

决策：前向 ≥3 个新簇且全部平仓后，若 3+3 的 MDD 与 worst20 都优于全 20，且
ann_3x3 ≥ ann_all20 − 1.5pct，切换到 3+3；否则维持全 20。不重解释、不中途改指标。

样本：2026-12-05 起，12 个月或 ≥3 个新簇（取较晚）。
主指标：MDD、worst20（配对、同日期）；次指标：ann、ratio。
停止：任一配置单簇回撤 >15% → 暂停并复核。
说明：本预注册在看过全样本与 OOS 干跑后写下；OOS 干跑只作基线，不作为证据；
真正证据是前向 ≥3 簇。"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--init", action="store_true", help="冻结协议 + 写基线（覆盖已有登记）")
    ap.add_argument("--status", action="store_true", help="只读登记与进度")
    args = ap.parse_args()

    if args.status and not args.init:
        if not OUT.exists():
            raise SystemExit(f"未登记：{OUT.relative_to(ROOT)}")
        d = json.loads(OUT.read_text(encoding="utf-8"))
        print(json.dumps({k: d.get(k) for k in
                          ("registered_at", "status", "required_clusters", "forward_clusters",
                           "decision", "baseline", "oos_dry_run", "verdict")},
                         ensure_ascii=False, indent=1))
        return
    if not args.init:
        ap.print_help()
        return

    d, mats, sessions_all, ev, _ = ACC.load_world()
    sym = mats["symbol"]
    start0 = max(pd.Timestamp(LR.ETF_WINDOW_START), sessions_all[0])
    start0 = min([t for t in sessions_all if t >= start0])
    sessions = [t for t in sessions_all if t >= start0]
    ev_w = ev[ev["date"] >= start0].copy().reset_index(drop=True)
    sess_idx = pd.DatetimeIndex(sessions)
    sess_pos = {t: i for i, t in enumerate(sessions)}

    tr, _ = LB.bond_total_return()
    cal = pd.read_parquet(LR.TR_FILE).set_index("date")["close"].sort_index().index
    bond_r = tr.reindex(cal).ffill().reindex(sess_idx).ffill().pct_change()
    tgt = pd.Series(1.0, index=sess_idx)
    tgt.iloc[0] = 0.0
    cash_r = LR.cash_series(sess_idx)
    prices = X.price_frame(d, {str(s) for s in sym.stack().dropna().unique()} | {"511010.SH"})

    def _run(slots: int, hold: int, ev_set: pd.DataFrame, init: float, start_t) -> dict:
        # 复用 pf.use_slots：这两条臂（全 20 日 / 3+3）改的是模块全局，必须还原，
        # 否则同进程后续调用方会继承 3 格（2026-12-12 test_etf_prereg_forward 现场）。
        with pf.use_slots(slots, hold):
            return LR.replay_joint(ev_set, sessions, prices, sym, div_r=bond_r, div_tgt=tgt,
                                   cash_r=cash_r, use_div=True, start=start_t,
                                   allow_open=False, entry_mode="close", init=init)

    def _entry_date(t) -> str | None:
        i = sess_pos.get(pd.Timestamp(t))
        return None if i is None or i + 1 >= len(sessions) else str(sessions[i + 1].date())

    def _mix(ev_set: pd.DataFrame, k: int, init: float, start_t) -> pd.Series:
        core = _run(k, 200, ev_set, init * k / 6, start_t)
        taken = {(t["industry"], t["entry"]) for t in core["trades"]}
        mask = ~ev_set.apply(
            lambda e: (e["industry"], _entry_date(e["date"])) in taken, axis=1)
        sat = _run(6 - k, 20, ev_set[mask].copy(), init * (6 - k) / 6, start_t)
        return core["equity"].add(sat["equity"], fill_value=0.0)

    def _metrics(eq: pd.Series) -> dict:
        m = pf.metrics(eq, pd.Series(1.0, index=eq.index))
        return dict(ann=round(m["cagr"], 4), mdd=round(m["max_dd"], 4),
                    worst20=round(m["worst20"], 4),
                    ratio=round(m["cagr"] / abs(m["max_dd"]), 3) if m["max_dd"] else None,
                    years=m["years"])

    def run_cfg(cfg: str, ev_set: pd.DataFrame, start_t) -> dict:
        if cfg == "all20":
            return _metrics(_run(6, 20, ev_set, pf.INIT, start_t)["equity"])
        if cfg == "3+3":
            return _metrics(_mix(ev_set, 3, pf.INIT, start_t))
        raise ValueError(cfg)

    # 簇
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

    # 基线：全样本
    base = {c: run_cfg(c, ev_w, start0) for c in ("all20", "3+3")}
    # OOS 干跑：前 4 簇 / 后 4 簇
    split = len(clusters) // 2
    early = ev_w[ev_w["cluster"] < split].copy()
    late = ev_w[ev_w["cluster"] >= split].copy()
    oos = {}
    for tag, sub in (("early", early), ("late", late)):
        start_t = sub["date"].min()
        oos[tag] = {c: run_cfg(c, sub, start_t) for c in ("all20", "3+3")}

    def verdict(m: dict) -> dict:
        tail_ok = (m["3+3"]["mdd"] > m["all20"]["mdd"]
                   and m["3+3"]["worst20"] > m["all20"]["worst20"])
        cost_ok = (m["3+3"]["ann"] >= m["all20"]["ann"] - COST_BUDGET)
        return dict(tail_ok=bool(tail_ok), cost_ok=bool(cost_ok),
                    switch=bool(tail_ok and cost_ok))

    payload = dict(
        registered_at=pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        status="COLLECTING",
        required_clusters=REQUIRED_CLUSTERS,
        evaluation_after="2027-12-05 或 ≥3 个新簇（取较晚）",
        forward_start="2026-12-05",
        forward_clusters=[],
        protocol=PROTOCOL,
        protocol_sha256=hashlib.sha256(PROTOCOL.encode("utf-8")).hexdigest(),
        configs={
            "all20": "6 格 HOLD=20，全事件",
            "3+3": "3 格 HOLD=200（核心）+ 3 格 HOLD=20（卫星），资本 3/6 + 3/6；"
                   "核心先跑，卫星只跑核心没吃到的事件（按进场日匹配）",
        },
        cost_budget_pct=COST_BUDGET * 100,
        clusters=[dict(id=i, events=int(sizes.get(i, 0)), first=str(ds[0].date()))
                  for i, ds in enumerate(clusters)],
        baseline=base,
        oos_split_cluster=split,
        oos_dry_run=oos,
        verdict=verdict(oos["late"]),
        decision=("switch_to_3x3" if verdict(oos["late"])["switch"] else "keep_all20"),
        note="OOS 干跑只作基线，不作为证据；真正证据是前向 ≥3 簇。"
             "每事件 1 载体与 live 的 2 载体是两套口径，本预注册用 1 载体。",
    )
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"registered → {OUT.relative_to(ROOT)}  sha256 {payload['protocol_sha256'][:12]}…")
    print("\n== 基线（全样本）==")
    for c in ("all20", "3+3"):
        m = base[c]
        print(f"  {c:<6} ann {m['ann']:+.2%}  mdd {m['mdd']:+.2%}  worst20 {m['worst20']:+.2%}  ratio {m['ratio']}")
    print("\n== OOS 干跑（前 4 簇 / 后 4 簇）==")
    for tag in ("early", "late"):
        for c in ("all20", "3+3"):
            m = oos[tag][c]
            print(f"  {tag:<5} {c:<6} ann {m['ann']:+.2%}  mdd {m['mdd']:+.2%}  "
                  f"worst20 {m['worst20']:+.2%}  ratio {m['ratio']}")
    v = payload["verdict"]
    print(f"\n决策（按 late 干跑）：tail_ok={v['tail_ok']}  cost_ok={v['cost_ok']}  "
          f"→ {payload['decision']}")
    print("注意：干跑不是证据；前向 ≥3 簇后再读。")


if __name__ == "__main__":
    main()
