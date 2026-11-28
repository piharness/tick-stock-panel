"""开盘触发探针：能否在信号日 09:25 用集合竞价价格触发同一条规则，提前一天进场。

问题（2026-11-29）：现行规则是「t0 收盘定信号 → t1 开盘限价买入」。
如果 t0 早盘 09:20–09:25 的集合竞价已经满足 F1/F2/F3/F6，能否在 t0 开盘就买，
比 t1 开盘早一天？

口径：
- 判定仍用 `etf_watch.scan` 的四条闸门（F1 区间 / F2 波动分位 / F3 市场状态 / F6 成交额），
  阈值 import，不复制。
- 09:25 可得信息集：t0−1 收盘的 vol20/volpct、市场状态、amt20，以及 t0 开盘价。
  **t0 当天的收盘收益未知**，所以 F2 只能用 t0−1 的 volpct（这是「早一天」的真实代价）。
- 行业开盘净值：用成分 ETF 的 open_adj / 前一日 close_adj − 1，按**前一日成交额**加权，
  乘到 t0−1 的行业净值上。与 `aggregate` 的「当日成交额加权」有细微差别（那是收盘口径）。
- 事件：`run_starts` + 同行业 60 交易日冷却，与 `build_events` 同一实现。
- 收益：进场价 → 第 20 个交易日收盘；相对收益 = 减同行业净值同期（从同一进场时刻起算）。
- t 按自然月聚簇，N 是月不是事件。

用法：python analysis/_probe_open_trigger.py
输出：data/etf_watch/_probe_open_trigger.json
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import etf_watch  # noqa: E402
import _diag_industry_etf_asym as core  # noqa: E402
import etf_watch_experiments as EX  # noqa: E402

OUT = ROOT / "data/etf_watch/_probe_open_trigger.json"
HOLD = etf_watch.HOLD


def monthly_stats(x: pd.DataFrame, ret_col: str, rel_col: str) -> dict:
    """月聚簇均值 + t；N 是月。"""
    if x.empty:
        return {"n": 0}
    mo = x.groupby("ym")[[ret_col, rel_col]].mean()
    out = {
        "n": int(len(x)),
        "months": int(len(mo)),
        "abs_bp": round(float(x[ret_col].mean()) * 1e4, 1),
        "abs_med_bp": round(float(x[ret_col].median()) * 1e4, 1),
        "rel_bp": round(float(x[rel_col].mean()) * 1e4, 1),
        "rel_med_bp": round(float(x[rel_col].median()) * 1e4, 1),
        "win": round(float((x[ret_col] > 0).mean()) * 100, 1),
        "rel_win": round(float((x[rel_col] > 0).mean()) * 100, 1),
        "p10_bp": round(float(np.nanpercentile(x[ret_col], 10)) * 1e4, 1),
    }
    if len(mo) > 6 and mo[rel_col].std(ddof=1) > 0:
        out["rel_t_month"] = round(
            float(mo[rel_col].mean() / (mo[rel_col].std(ddof=1) / np.sqrt(len(mo)))), 2
        )
    else:
        out["rel_t_month"] = None
    return out


def open_panel(d: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """行业开盘缺口收益 + 行业当日最大 amt20（都用 t0−1 可知的权重/流动性）。"""
    x = d.sort_values(["symbol", "date"]).copy()
    x["open_adj"] = x["open"] * x["close_adj"] / x["close"].where(x["close"] > 0)
    g = x.groupby("symbol", sort=False)
    x["gap"] = x["open_adj"] / g["close_adj"].shift(1) - 1
    x["w_prev"] = g["amount"].shift(1)
    x["amt20_prev"] = g["amt20"].shift(1)
    x["dd52_prev"] = g["dd52"].shift(1)

    use = x[
        x["industry"].notna()
        & x["gap"].notna()
        & x["w_prev"].notna()
        & (x["w_prev"] > 0)
        & (x["amt20_prev"] >= core.MIN_AMT)
        & x["dd52_prev"].notna()
    ]
    rows = []
    for (ind, dt), grp in use.groupby(["industry", "date"], sort=True):
        w = grp["w_prev"].to_numpy(float)
        r = grp["gap"].to_numpy(float)
        m = np.isfinite(r) & np.isfinite(w)
        rows.append(
            {
                "industry": ind,
                "date": dt,
                "gap_ind": float(np.sum(r[m] * w[m]) / w[m].sum()) if m.any() else 0.0,
                "amt20_max": float(np.nanmax(grp["amt20_prev"].to_numpy(float))),
            }
        )
    p = pd.DataFrame(rows)
    gap = p.pivot(index="date", columns="industry", values="gap_ind").sort_index()
    amt = p.pivot(index="date", columns="industry", values="amt20_max").sort_index()
    return gap, amt


def main() -> None:
    etf, _ = etf_watch.fresh_etf()
    idx, _ = etf_watch.fresh_index()
    d, _ = core.load(etf_raw=etf)

    m = EX.scan_history(d, idx)
    mats = EX.daily_matrices(m)
    status, dd, sym = mats["status"], mats["dd"], mats["symbol"]
    ev = EX.build_events(status, dd)

    nav, panel = etf_watch.build_nav(d, sessions=10 ** 6)
    sessions = list(nav.index)
    pos = {t: i for i, t in enumerate(sessions)}
    rets = panel.pivot(index="date", columns="industry", values="ind_ret").sort_index()
    rets = rets.reindex(index=nav.index, columns=nav.columns)

    gap, amt20_max = open_panel(d)
    gap = gap.reindex(index=nav.index, columns=nav.columns).fillna(0.0)
    amt20_max = amt20_max.reindex(index=nav.index, columns=nav.columns)

    nav_prev = nav.shift(1)
    nav_open = nav_prev * (1.0 + gap)
    hi_prev = nav_prev.rolling(250, min_periods=200).max()
    dd_open = nav_open / np.maximum(hi_prev, nav_open) - 1.0

    r = nav.pct_change()
    volz = r.rolling(20, min_periods=15).std()
    volpct_prev = volz.rolling(500, min_periods=250).rank(pct=True).shift(1)

    regime = core.market_regime(idx_raw=idx).set_index("date")["state"]
    regime_prev = regime.reindex(nav.index).shift(1)

    # 停更：t0−1 时该行业最后一根有效收益距今几个交易日
    last_valid = {}
    for c in nav.columns:
        v = pd.Series(np.arange(len(sessions)), index=sessions).where(rets[c].notna()).ffill()
        last_valid[c] = v
    stale_prev = pd.DataFrame(
        {c: (np.arange(len(sessions)) - 1 - last_valid[c].to_numpy(float)) for c in nav.columns},
        index=nav.index,
    )

    # ---- 09:25 判定矩阵
    f1 = (dd_open <= etf_watch.LOW) & (dd_open > etf_watch.DEEP)
    f2 = volpct_prev > etf_watch.VOL_HI
    f3 = regime_prev.ne("上行·低波").to_numpy()[:, None]  # Series → 按行广播，不能让它按列对齐
    f6 = amt20_max >= etf_watch.MIN_TRADE_AMT
    ok_stale = stale_prev <= 3
    cand_open = f1 & f2 & f3 & f6 & ok_stale
    st_open = pd.DataFrame(
        np.where(cand_open, "CANDIDATE", np.where(dd_open <= etf_watch.DEEP, "BLOCKED_F1", "OTHER")),
        index=nav.index,
        columns=nav.columns,
    )

    # 事件：段首 + 60 日冷却
    enter = etf_watch.run_starts(cand_open)
    open_events: list[dict] = []
    for ind in nav.columns:
        last = -10 ** 9
        for t in nav.index[enter[ind].fillna(False)]:
            i = pos[t]
            if i - last < etf_watch.COOLDOWN:
                continue
            last = i
            open_events.append({"date": t, "industry": ind, "i": i})

    # ---- 价格与载体
    prices = EX.price_frame(d, {str(s) for s in sym.stack().dropna().unique()})
    sym_prev = sym.shift(1)

    def carrier(t: pd.Timestamp, ind: str, use_prev: bool) -> str | None:
        src = sym_prev if use_prev else sym
        try:
            s = src.at[t, ind]
        except KeyError:
            return None
        return str(s) if isinstance(s, str) else None

    def ret_from(sym_: str, entry_px: float, exit_i: int) -> float | None:
        px = prices.get(sym_)
        if px is None or exit_i >= len(sessions):
            return None
        xt = sessions[exit_i]
        if xt not in px.index or not np.isfinite(px.at[xt, "close_adj"]):
            return None
        return float(px.at[xt, "close_adj"]) / entry_px - 1.0

    def bench(ind: str, t0: pd.Timestamp, exit_t: pd.Timestamp, from_open: bool) -> float | None:
        if ind not in nav.columns or t0 not in nav.index or exit_t not in nav.index:
            return None
        p0 = float(nav_open.at[t0, ind]) if from_open else float(nav.at[t0, ind])
        p1 = float(nav.at[exit_t, ind])
        if not np.isfinite(p0) or not np.isfinite(p1) or p0 == 0:
            return None
        return p1 / p0 - 1.0

    # ---- A. 开盘规则事件
    recs = []
    for e in open_events:
        t, ind, i = e["date"], e["industry"], e["i"]
        if i + HOLD >= len(sessions):
            continue
        s = carrier(t, ind, use_prev=True)
        px = prices.get(s) if s else None
        if px is None or t not in px.index or not np.isfinite(px.at[t, "open_adj"]):
            continue
        entry = float(px.at[t, "open_adj"])
        exit_t = sessions[i + HOLD]
        rr = ret_from(s, entry, i + HOLD)
        bb = bench(ind, t, exit_t, from_open=True)
        if rr is None or bb is None:
            continue
        recs.append(
            {
                "date": t,
                "ym": t.strftime("%Y-%m"),
                "industry": ind,
                "symbol": s,
                "entry": "t0_open",
                "ret": rr,
                "rel": rr - bb,
                "dd_prev": float(dd.at[sessions[i - 1], ind]) if sessions[i - 1] in dd.index else np.nan,
                "dd_open": float(dd_open.at[t, ind]),
                "dd_close": float(dd.at[t, ind]) if t in dd.index else np.nan,
                "volpct_prev": float(volpct_prev.at[t, ind]),
                "state_prev": regime_prev.at[t] if t in regime_prev.index else None,
            }
        )
    xo = pd.DataFrame(recs)

    # ---- B. 基线事件（40 个），t1 开盘进场
    base = []
    for _, row in ev.iterrows():
        t0 = pd.Timestamp(row["date"])
        ind = row["industry"]
        i = pos[t0]
        if i + HOLD + 1 >= len(sessions):
            continue
        s = carrier(t0, ind, use_prev=False)
        px = prices.get(s) if s else None
        if px is None:
            continue
        t1 = sessions[i + 1]
        exit_t = sessions[i + 1 + HOLD]
        if t1 not in px.index or not np.isfinite(px.at[t1, "open_adj"]):
            continue
        entry = float(px.at[t1, "open_adj"])
        rr = ret_from(s, entry, i + 1 + HOLD)
        bb = bench(ind, t1, exit_t, from_open=True)
        if rr is None or bb is None:
            continue
        base.append(
            {
                "date": t0,
                "ym": t0.strftime("%Y-%m"),
                "industry": ind,
                "symbol": s,
                "entry": "t1_open",
                "ret": rr,
                "rel": rr - bb,
                "dd_prev": float(dd.at[sessions[i - 1], ind]) if sessions[i - 1] in dd.index else np.nan,
                "dd_open": float(dd_open.at[t0, ind]),
                "dd_close": float(dd.at[t0, ind]) if t0 in dd.index else np.nan,
                "volpct_prev": float(volpct_prev.at[t0, ind]),
            }
        )
    xb = pd.DataFrame(base)

    # ---- C. 同一事件、同一出场：t0 开盘 vs t1 开盘（只差进场价）
    same = []
    for _, row in ev.iterrows():
        t0 = pd.Timestamp(row["date"])
        ind = row["industry"]
        i = pos[t0]
        if i + HOLD + 1 >= len(sessions):
            continue
        s = carrier(t0, ind, use_prev=False)
        px = prices.get(s) if s else None
        if px is None or t0 not in px.index or sessions[i + 1] not in px.index:
            continue
        p0 = px.at[t0, "open_adj"]
        p1 = px.at[sessions[i + 1], "open_adj"]
        xt = sessions[i + 1 + HOLD]
        if not (np.isfinite(p0) and np.isfinite(p1)) or xt not in px.index:
            continue
        xc = float(px.at[xt, "close_adj"])
        same.append(
            {
                "date": t0,
                "ym": t0.strftime("%Y-%m"),
                "industry": ind,
                "early_bp": round((xc / p0 - 1) * 1e4, 1),
                "base_bp": round((xc / p1 - 1) * 1e4, 1),
                "diff_bp": round((xc / p0 - xc / p1) * 1e4, 1),
                "open_move_bp": round((p1 / p0 - 1) * 1e4, 1),
                "day_move_bp": round((float(px.at[t0, "close_adj"]) / p0 - 1) * 1e4, 1),
                "dd_prev": round(float(dd.at[sessions[i - 1], ind]) * 1e4, 1),
                "dd_open": round(float(dd_open.at[t0, ind]) * 1e4, 1),
                "dd_close": round(float(dd.at[t0, ind]) * 1e4, 1),
                "volpct_t": round(float(volpct_prev.at[sessions[i + 1], ind]) * 100, 1),
            }
        )
    xs = pd.DataFrame(same)

    # ---- F. 按「进场日」对齐两套规则（同一进场日 = 同一笔交易）
    close_keys: dict[tuple[pd.Timestamp, str], pd.Timestamp] = {}
    for _, row in ev.iterrows():
        t0 = pd.Timestamp(row["date"])
        i = pos[t0]
        if i + 1 < len(sessions):
            close_keys[(sessions[i + 1], row["industry"])] = t0
    open_keys = {(e["date"], e["industry"]): e for e in open_events}

    def trade(ind: str, entry_t: pd.Timestamp, use_prev_carrier: bool, signal_t: pd.Timestamp):
        i = pos[entry_t]
        s = carrier(signal_t, ind, use_prev=use_prev_carrier)
        px = prices.get(s) if s else None
        if px is None or entry_t not in px.index or not np.isfinite(px.at[entry_t, "open_adj"]):
            return None
        if i + HOLD >= len(sessions):
            return None
        rr = ret_from(s, float(px.at[entry_t, "open_adj"]), i + HOLD)
        bb = bench(ind, entry_t, sessions[i + HOLD], from_open=True)
        if rr is None or bb is None:
            return None
        return {"symbol": s, "ret": rr, "rel": rr - bb}

    rows = []
    for key in sorted(set(close_keys) | set(open_keys)):
        t, ind = key
        in_close, in_open = key in close_keys, key in open_keys
        if in_close:
            tr = trade(ind, t, use_prev_carrier=False, signal_t=close_keys[key])
        else:
            tr = trade(ind, t, use_prev_carrier=True, signal_t=t)
        if tr is None:
            continue
        nxt = sessions[pos[t] + 1] if pos[t] + 1 < len(sessions) else None
        rows.append({
            "entry_date": t.strftime("%Y-%m-%d"), "ym": t.strftime("%Y-%m"), "industry": ind,
            "close_rule": in_close, "open_rule": in_open,
            "close_would_enter_next": bool(nxt is not None and (nxt, ind) in close_keys),
            "symbol": tr["symbol"], "ret": tr["ret"], "rel": tr["rel"],
        })
    cmp = pd.DataFrame(rows)

    def cell(mask, label):
        g = cmp[mask]
        d = monthly_stats(g, "ret", "rel")
        d["bucket"] = label
        return d

    set_stats = [
        cell(cmp.close_rule & cmp.open_rule, "both"),
        cell(cmp.open_rule & ~cmp.close_rule, "open_only"),
        cell(cmp.close_rule & ~cmp.open_rule, "close_only"),
        cell(cmp.open_rule & ~cmp.close_rule & cmp.close_would_enter_next, "open_only_early"),
        cell(cmp.open_rule & ~cmp.close_rule & ~cmp.close_would_enter_next, "open_only_extra"),
    ]

    # 真正「早一天」的那批：开盘规则 t 入场 vs 收盘规则 t+1 入场（各自持 20 日）
    early_rows = []
    for _, r in cmp[cmp.open_rule & ~cmp.close_rule & cmp.close_would_enter_next].iterrows():
        t = pd.Timestamp(r.entry_date)
        i = pos[t]
        if i + HOLD + 1 >= len(sessions):
            continue
        ind = r.industry
        early = trade(ind, t, use_prev_carrier=True, signal_t=t)
        late = trade(ind, sessions[i + 1], use_prev_carrier=False, signal_t=t)
        if early is None or late is None:
            continue
        early_rows.append({
            "date": r.entry_date, "industry": ind,
            "early_ret_bp": round(early["ret"] * 1e4, 1),
            "late_ret_bp": round(late["ret"] * 1e4, 1),
            "early_rel_bp": round(early["rel"] * 1e4, 1),
            "late_rel_bp": round(late["rel"] * 1e4, 1),
            "diff_bp": round((early["ret"] - late["ret"]) * 1e4, 1),
        })
    xearly = pd.DataFrame(early_rows)


    # ---- E. 分解：40 个事件在 t0 开盘/收盘的位置与「提前一天」的价格差
    dec = xs.copy()
    dec["open_cross"] = dec.dd_open <= -3500
    dec["prev_in"] = dec.dd_prev <= -3500

    out = {
        "meta": {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "window": [str(min(sessions[0], ev.date.min()).date()), str(max(sessions[-1], ev.date.max()).date())],
            "baseline_events": int(len(xb)),
            "baseline_months": int(xb.ym.nunique()) if len(xb) else 0,
            "open_events": int(len(xo)),
            "open_months": int(xo.ym.nunique()) if len(xo) else 0,
            "hold_sessions": HOLD,
            "note": "开盘规则的 F2 用 t0−1 的 volpct（09:25 不可知 t0 收盘收益）；t0 开盘价本身就是 09:25 集合竞价清算价。",
        },
        "baseline_t1_open": monthly_stats(xb, "ret", "rel"),
        "open_rule_t0_open": monthly_stats(xo, "ret", "rel"),
        "entry_set_compare": set_stats,
        "early_vs_late": {
            "n": int(len(xearly)),
            "diff_bp": round(float(xearly.diff_bp.mean()), 1) if len(xearly) else None,
            "early_rel_bp": round(float(xearly.early_rel_bp.mean()), 1) if len(xearly) else None,
            "late_rel_bp": round(float(xearly.late_rel_bp.mean()), 1) if len(xearly) else None,
            "rows": xearly.to_dict("records"),
        },
        "same_exit_early_vs_base": {
            "n": int(len(xs)),
            "early_bp": round(float(xs.early_bp.mean()), 1) if len(xs) else None,
            "base_bp": round(float(xs.base_bp.mean()), 1) if len(xs) else None,
            "diff_bp": round(float(xs.diff_bp.mean()), 1) if len(xs) else None,
            "diff_med_bp": round(float(xs.diff_bp.median()), 1) if len(xs) else None,
            "open_move_med_bp": round(float(xs.open_move_bp.median()), 1) if len(xs) else None,
            "day_move_med_bp": round(float(xs.day_move_bp.median()), 1) if len(xs) else None,
            "early_better": int((xs.diff_bp > 0).sum()) if len(xs) else 0,
        },
        "trigger_decomposition": {
            "n": int(len(dec)),
            "dd_prev_in_band": int(dec.prev_in.sum()),
            "dd_open_in_band": int(dec.open_cross.sum()),
            "dd_open_cross_only": int((dec.open_cross & ~dec.prev_in).sum()),
            "open_cross_and_kept": int((dec.open_cross & (dec.dd_close <= -3500)).sum()),
            "open_cross_recovered": int((dec.open_cross & (dec.dd_close > -3500)).sum()),
        },
        "events_open_rule": xo.assign(
            date=xo.date.dt.strftime("%Y-%m-%d"),
            dd_prev=(xo.dd_prev * 1e4).round(1),
            dd_open=(xo.dd_open * 1e4).round(1),
            dd_close=(xo.dd_close * 1e4).round(1),
            ret=(xo.ret * 1e4).round(1),
            rel=(xo.rel * 1e4).round(1),
        ).to_dict("records"),
        "events_baseline": xb.assign(
            date=xb.date.dt.strftime("%Y-%m-%d"),
            dd_prev=(xb.dd_prev * 1e4).round(1),
            dd_open=(xb.dd_open * 1e4).round(1),
            dd_close=(xb.dd_close * 1e4).round(1),
            ret=(xb.ret * 1e4).round(1),
            rel=(xb.rel * 1e4).round(1),
        ).to_dict("records"),
        "events_same_exit": xs.assign(date=xs.date.dt.strftime("%Y-%m-%d")).to_dict("records"),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=float), encoding="utf-8")

    print(json.dumps({k: v for k, v in out.items() if not k.startswith("events_")},
                     ensure_ascii=False, indent=2, default=float))
    print("\n-- entry-set compare --")
    for d in set_stats:
        print(json.dumps(d, ensure_ascii=False))
    print("\n-- early vs late (same signal, 20 sessions each) --")
    print(xearly.to_string(index=False) if len(xearly) else "(none)")
    print("\n-- same-exit detail (bp) --")
    print(xs[["date", "industry", "early_bp", "base_bp", "diff_bp", "open_move_bp",
              "day_move_bp", "dd_prev", "dd_open", "dd_close"]].to_string(index=False))
    print(f"\nwritten {OUT}")


if __name__ == "__main__":
    main()
