"""ETF 策略证伪：三条独立的攻击，一个脚本，一份结果。

对应 `docs/structural-edge/etf-strategy-falsification.md` 的 A1/A2/A4/A5/A6/A8/A3。

    backend/.venv/Scripts/python.exe analysis/_diag_etf_falsification.py            # 全部
    backend/.venv/Scripts/python.exe analysis/_diag_etf_falsification.py --part beta
    backend/.venv/Scripts/python.exe analysis/_diag_etf_falsification.py --part horizon
    backend/.venv/Scripts/python.exe analysis/_diag_etf_falsification.py --part carrier

三部分共用 `_diag_industry_etf_asym` 的口径（分类、复权、dd52、行业净值），不另写一份。

为什么需要它：`_diag_etf_strategy_result.json` 只报 EV/笔，不报「相对等权」，
也不报「每槽位日」。这两件事决定了策略是 α 还是 β、止损值不值——
是本次证伪里唯一能翻转已有结论的两个量。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _diag_industry_etf_asym as core  # noqa: E402

COST = 0.0006
OUT = Path(__file__).resolve().parent / "_diag_etf_falsification_result.json"
pd.set_option("display.width", 220, "display.max_columns", 30)


def load_panel():
    d, _ = core.load()
    p = core.aggregate(d).sort_values(["industry", "date"]).reset_index(drop=True)
    p["volpct"] = p.groupby("industry")["vol20"].transform(
        lambda s: s.rolling(500, min_periods=250).rank(pct=True))
    ret = p.pivot(index="date", columns="industry", values="ind_ret").sort_index()
    cum = (1 + ret.fillna(0)).cumprod()
    dd = p.pivot(index="date", columns="industry", values="dd52").sort_index()
    vp = p.pivot(index="date", columns="industry", values="volpct").sort_index()
    return d, p, ret, cum, dd, vp


def build_events(cum, dd, vp) -> list[tuple[str, pd.Timestamp, int]]:
    """复刻 block_exit：dd 首次进 [−50,−35] + volpct>66%，同行业 60 日冷却。"""
    idxs = cum.index
    pos = {t: i for i, t in enumerate(idxs)}
    flag = (dd <= -0.35) & (dd > -0.50)
    enters = flag & ~flag.shift(1, fill_value=False)
    out, last = [], {}
    for ind in enters.columns:
        for t in enters.index[enters[ind].fillna(False).to_numpy()]:
            if ind in last and pos[t] - pos[last[ind]] < 60:
                continue
            last[ind] = t
            i = pos[t]
            if i + 61 >= len(idxs) or not (vp[ind].get(t, 0) or 0) > 0.66:
                continue
            out.append((ind, t, i))
    return out


def load_index() -> pd.Series:
    h = pd.read_parquet(ROOT / "data" / "backfill_20261117" / "index_daily_full.parquet",
                        columns=["symbol", "date", "close"])
    h = h[h["symbol"] == "000300.SH"].copy()
    h["date"] = pd.to_datetime(h["date"])
    return h.sort_values("date").set_index("date")["close"]


def _stat(x: pd.Series) -> dict:
    x = pd.Series(x).dropna()
    t = float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x)))) if len(x) > 2 else None
    return dict(n=int(len(x)), mean_bp=round(float(x.mean()) * 1e4, 1),
                med_bp=round(float(x.median()) * 1e4, 1),
                win=round(float((x > 0).mean()) * 100, 1),
                t=None if t is None else round(t, 2))


def part_beta() -> dict:
    """A1 β 分解 + A2 有效样本 + A5 去一法 + A6 槽位日。"""
    d, p, ret, cum, dd, vp = load_panel()
    events = build_events(cum, dd, vp)
    idxs = cum.index
    pos = {t: i for i, t in enumerate(idxs)}
    mkt = (1 + ret.mean(axis=1).fillna(0)).cumprod()
    hs = load_index().reindex(idxs).ffill()
    hdd = hs / hs.rolling(250, min_periods=200).max() - 1

    rows = []
    for ind, t, i in events:
        j = i + 21
        path = (cum[ind].iloc[i + 1:j + 1] / cum[ind].iloc[i + 1] - 1).to_numpy()
        hit = np.where(path <= -0.03)[0]
        r20 = float(cum[ind].iloc[j] / cum[ind].iloc[i + 1] - 1)
        rows.append(dict(
            industry=ind, date=str(t.date()),
            r20=float(r20), r20_mkt=float(mkt.iloc[j] / mkt.iloc[i + 1] - 1),
            r20_hs300=float(hs.iloc[j] / hs.iloc[i + 1] - 1),
            dd=float(dd[ind].iloc[i]), dd_hs300=float(hdd.iloc[i]),
            volpct=float(vp[ind].iloc[i]),
            stop_day=int(hit[0] + 1) if len(hit) else None,
            r_stop3=float(path[hit[0]]) if len(hit) else float(r20),
            # 200 日：只有窗口足够时才算，避免把截断当亏损
            r200=(float(cum[ind].iloc[i + 201] / cum[ind].iloc[i + 1] - 1)
                  if i + 201 < len(idxs) else None),
        ))
    e = pd.DataFrame(rows)
    e["excess_mkt"] = e["r20"] - e["r20_mkt"]
    e["excess_hs300"] = e["r20"] - e["r20_hs300"]
    net = e["r20"] - COST

    best = net.idxmax()
    loo = [(e.loc[k, "industry"], str(e.loc[k, "date"]), round(float(net.drop(k).mean()) * 1e4, 1))
           for k in net.index]
    hold_stop = np.where(e["stop_day"].notna(), e["stop_day"].astype(float), 20.0)
    stop_r = (e["r_stop3"] - COST).to_numpy()

    out = dict(
        n_events=int(len(e)),
        window=[str(e["date"].min()), str(e["date"].max())],
        months=int(pd.to_datetime(e["date"]).dt.to_period("M").nunique()),
        by_year=pd.to_datetime(e["date"]).dt.year.value_counts().sort_index().to_dict(),
        r20=_stat(e["r20"]), r20_mkt=_stat(e["r20_mkt"]), r20_hs300=_stat(e["r20_hs300"]),
        excess_mkt=_stat(e["excess_mkt"]), excess_hs300=_stat(e["excess_hs300"]),
        beta_share_pct=round(float(e["r20_mkt"].mean() / e["r20"].mean()) * 100, 1),
        ev_net_bp=round(float(net.mean()) * 1e4, 1),
        leave_one_out=[dict(drop_industry=a, drop_date=b, ev_bp=c) for a, b, c in loo],
        loo_range_bp=[min(x[2] for x in loo), max(x[2] for x in loo)],
        drop_best=dict(industry=e.loc[best, "industry"], date=str(e.loc[best, "date"]),
                       r20_bp=round(float(net.loc[best]) * 1e4, 1),
                       ev_after_drop_bp=round(float(net.drop(best).mean()) * 1e4, 1),
                       share_of_total_pct=round(float(net.loc[best] / net.sum()) * 100, 1)),
        stop=dict(
            no_stop=dict(ev_per_trade_bp=round(float(net.mean()) * 1e4, 1), hold_days=20.0,
                         ev_per_slot_day_bp=round(float(net.mean()) / 20 * 1e4, 1)),
            stop3=dict(ev_per_trade_bp=round(float(stop_r.mean()) * 1e4, 1),
                       hold_days=round(float(hold_stop.mean()), 1),
                       ev_per_slot_day_bp=round(float(stop_r.mean() / hold_stop.mean()) * 1e4, 1),
                       fired=int(e["stop_day"].notna().sum()),
                       mean_stop_day=round(float(e.loc[e["stop_day"].notna(), "stop_day"].mean()), 1)),
        ),
        dd_hs300_med_pct=round(float(e["dd_hs300"].median()) * 100, 1),
        hs300_below_20pct=int((e["dd_hs300"] < -0.20).sum()),
        events=e.to_dict(orient="records"),
    )
    print("== A1 β 分解 ==")
    for k in ("r20", "r20_mkt", "r20_hs300", "excess_mkt", "excess_hs300"):
        print(f"  {k:<14}", out[k])
    print(f"  β 占比 {out['beta_share_pct']}%  扣费 EV {out['ev_net_bp']}bp")
    print(f"== A2 有效样本 ==  {out['months']} 个自然月  {out['by_year']}")
    print(f"== A5 去一法 ==  区间 {out['loo_range_bp']}bp  删最好一笔 {out['drop_best']}")
    print(f"== A6 槽位日 ==  {out['stop']}")
    return out


def part_horizon() -> dict:
    """A4 多周期 + ETF 年龄分层（产品创设偏差是否成立）。"""
    d, p, ret, cum, dd, vp = load_panel()
    events = build_events(cum, dd, vp)
    idxs = cum.index
    rows = []
    for ind, t, i in events:
        rec = dict(industry=ind, date=str(t.date()))
        for h in (5, 20, 60, 120, 200):
            rec[f"r{h}"] = (float(cum[ind].iloc[i + 1 + h] / cum[ind].iloc[i + 1] - 1)
                            if i + 1 + h < len(idxs) else None)
        rows.append(rec)
    e = pd.DataFrame(rows)
    hold = {k: _stat(e[f"r{k}"]) for k in (5, 20, 60, 120, 200)}
    print("== A4 17 事件的多周期收益 ==")
    for k, v in hold.items():
        print(f"  {k:>3} 日 {v}")

    # 年龄分层：触发条件只保留 dd，不加 F2，避免与主口径混淆
    x = d[d["industry"].notna() & d["close_adj"].notna() & (d["amt20"] >= 1.5e7)].copy()
    x = x.sort_values(["symbol", "date"])
    first = x.groupby("symbol")["date"].transform("min")
    x["age_d"] = (x["date"] - first).dt.days
    x["fwd20"] = x.groupby("symbol")["close_adj"].transform(lambda s: s.shift(-21) / s - 1)
    x["fwd200"] = x.groupby("symbol")["close_adj"].transform(lambda s: s.shift(-201) / s - 1)
    flag = (x["dd52"] <= -0.35) & (x["dd52"] > -0.50)
    x["enter"] = flag & ~flag.groupby(x["symbol"]).shift(1, fill_value=False)
    ev = x[x["enter"]].dropna(subset=["fwd20"])
    bins = [(0, 365, "<1 年"), (365, 730, "1–2 年"), (730, 1825, "2–5 年"), (1825, 10 ** 6, ">5 年")]
    age = []
    for lo, hi, tag in bins:
        s = ev[(ev["age_d"] >= lo) & (ev["age_d"] < hi)]
        if not len(s):
            continue
        v20, v200 = s["fwd20"].dropna(), s["fwd200"].dropna()
        age.append(dict(bucket=tag, n=int(len(s)), fwd20_mean_bp=round(float(v20.mean()) * 1e4, 0),
                        fwd20_med_bp=round(float(v20.median()) * 1e4, 0),
                        win20=round(float((v20 > 0).mean()) * 100, 0),
                        fwd200_mean_bp=round(float(v200.mean()) * 1e4, 0),
                        fwd200_med_bp=round(float(v200.median()) * 1e4, 0),
                        win200=round(float((v200 > 0).mean()) * 100, 0)))
    print("\n== ETF 年龄分层（假设：年轻 ETF 更差 → 数据不支持）==")
    for r in age:
        print("  ", r)
    return dict(holding=hold, events=e.to_dict(orient="records"), age_buckets=age)


def part_carrier() -> dict:
    """A8 信号在合成净值上、成交在单只 ETF 上。"""
    d, p, ret, cum, dd, vp = load_panel()
    events = build_events(cum, dd, vp)
    idxs = cum.index
    x = d.copy()
    x["fwd20"] = x.groupby("symbol")["close_adj"].transform(lambda s: s.shift(-21) / s - 1)
    x["fwd200"] = x.groupby("symbol")["close_adj"].transform(lambda s: s.shift(-201) / s - 1)

    rows = []
    for ind, t, i in events:
        day = x[(x["date"] == t) & (x["industry"] == ind) & (x["amt20"] >= 5e7)]
        day = day.sort_values("amt20", ascending=False).head(2)
        comp = dict(
            dd_comp=float(dd[ind].iloc[i]),
            r20_comp=float(cum[ind].iloc[i + 21] / cum[ind].iloc[i + 1] - 1),
            r200_comp=(float(cum[ind].iloc[i + 201] / cum[ind].iloc[i + 1] - 1)
                       if i + 201 < len(idxs) else None),
        )
        if day.empty:
            rows.append(dict(industry=ind, date=str(t.date()), symbol=None, **comp,
                             dd_carrier=None, r20_carrier=None, r200_carrier=None))
            continue
        for _, r in day.iterrows():
            rows.append(dict(industry=ind, date=str(t.date()), symbol=r["symbol"], name=r["name"],
                             dd_carrier=float(r["dd52"]) if pd.notna(r["dd52"]) else None,
                             r20_carrier=r["fwd20"], r200_carrier=r["fwd200"], **comp))
    e = pd.DataFrame(rows)
    ok = e.dropna(subset=["dd_carrier"])
    inside = (ok["dd_carrier"] < -0.35) & (ok["dd_carrier"] > -0.50)
    out = dict(
        n_carriers=int(len(ok)),
        inside_band=int(inside.sum()),
        inside_pct=round(float(inside.mean()) * 100, 0),
        dd_carrier_med_pct=round(float(ok["dd_carrier"].median()) * 100, 1),
        dd_comp_med_pct=round(float(ok["dd_comp"].median()) * 100, 1),
        dd_range_pct=[round(float(ok["dd_carrier"].min()) * 100, 1),
                      round(float(ok["dd_carrier"].max()) * 100, 1)],
        r20_carrier_mean_bp=round(float(ok["r20_carrier"].mean()) * 1e4, 0),
        r20_comp_mean_bp=round(float(ok["r20_comp"].mean()) * 1e4, 0),
        r20_carrier_med_bp=round(float(ok["r20_carrier"].median()) * 1e4, 0),
        r20_comp_med_bp=round(float(ok["r20_comp"].median()) * 1e4, 0),
        r20_gap_mean_bp=round(float((ok["r20_carrier"] - ok["r20_comp"]).mean()) * 1e4, 0),
        worst_carrier_gap_med_bp=round(float(
            ok.groupby(["industry", "date"]).apply(
                lambda g: g["r20_carrier"].min() - g["r20_comp"].iloc[0], include_groups=False
            ).median()) * 1e4, 0),
        carriers=e.to_dict(orient="records"),
    )
    print("== A8 合成 vs 载体 ==")
    for k, v in out.items():
        if k != "carriers":
            print(f"  {k} = {v}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", choices=["beta", "horizon", "carrier", "all"], default="all")
    args = ap.parse_args()

    res = {}
    if args.part in ("beta", "all"):
        res["beta"] = part_beta()
    if args.part in ("horizon", "all"):
        res["horizon"] = part_horizon()
    if args.part in ("carrier", "all"):
        res["carrier"] = part_carrier()

    if args.part == "all":
        payload = dict(built_at=pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
                       source="analysis/_diag_etf_falsification.py",
                       note="证伪快照：不随每日行情刷新；三项攻击共用 _diag_industry_etf_asym 口径",
                       **res)
        OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str),
                       encoding="utf-8")
        print(f"\nwrote {OUT}")


if __name__ == "__main__":
    main()
