"""Scratch v2: 最近一个月大盘形态历史类比 + 分层验证（走势 + 量能，21 日窗口）。

v1 只列了 top15，样本太少、也没验证「像」是否真有信息。v2 加：
  1) 全候选带 forward 收益，按距离分层，非重叠采样（stride = 20）做统计
  2) 无条件基线（同样非重叠）对照
  3) 距离 vs 之后收益的秩相关（非重叠子样本）

输出：data/.scratch/analog/lastmonth_analog.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "analog" / "lastmonth_analog.json"

L, H = 21, 20
START = "1997-01-01"
EMBARGO = 63
SEP = 40


def load(sym: str) -> pd.DataFrame:
    d = pd.read_parquet(IDX / f"{sym}.parquet")
    d["date"] = pd.to_datetime(d["date"])
    d = d.sort_values("date").reset_index(drop=True)
    return d[d["date"] >= START].reset_index(drop=True)


def build(d: pd.DataFrame):
    close = d["close"].to_numpy(float)
    vol = d["volume"].to_numpy(float)
    dates = d["date"].to_numpy()
    logc = np.log(close)
    vs = pd.Series(vol)
    u_all = np.log(vs / vs.rolling(20).mean()).to_numpy()
    return close, vol, dates, logc, u_all


def window_vec(logc, u_all, s, e):
    p = logc[s : e + 1]
    sd = np.diff(p).std(ddof=1)
    if not np.isfinite(sd) or sd < 1e-6:
        return None
    u = u_all[s : e + 1]
    if np.isnan(u).any():
        return None
    return (p - p[0]) / sd, u, sd


def analyse(sym: str, w_price=0.65, w_vol=0.35):
    d = load(sym)
    close, vol, dates, logc, u_all = build(d)
    n = len(d)
    cur_s, cur_e = n - L, n - 1
    yc, uc, sd_c = window_vec(logc, u_all, cur_s, cur_e)

    cands = []
    for e in range(L - 1, n - H):
        s = e - L + 1
        if s < 19 or e > cur_e - EMBARGO:
            continue
        w = window_vec(logc, u_all, s, e)
        if w is None:
            continue
        y, u, sd = w
        fwd = close[e + 1 : e + H + 1] / close[e] - 1
        win_seg = close[s : e + 1]
        fwd_seg = close[e + 1 : e + H + 1]
        cands.append(
            dict(
                e=e,
                s=s,
                y=y,
                u=u,
                sd=sd,
                fwd_ret=float(close[e + H] / close[e] - 1),
                fwd_max=float(fwd.max()),
                fwd_min=float(fwd.min()),
                fwd_h1=float(close[e + 10] / close[e] - 1),
                fwd_h2=float(close[e + H] / close[e + 10] - 1),
                win_ret=float(close[e] / close[s] - 1),
                win_vol_chg=float(np.nanmean(vol[s : e + 1]) / np.nanmean(vol[max(0, s - 20) : s]) - 1),
                fwd_vol_chg=float(np.nanmean(vol[e + 1 : e + H + 1]) / np.nanmean(vol[s : e + 1]) - 1),
                fwd_sigma=float(np.diff(logc[e : e + H + 1]).std(ddof=1) * np.sqrt(252)),
                break_low=bool(fwd_seg.min() < win_seg.min()),
                break_high=bool(fwd_seg.max() > win_seg.max()),
            )
        )

    ys = np.vstack([c["y"] for c in cands]).std()
    us = np.vstack([c["u"] for c in cands]).std()
    for c in cands:
        dy = (c["y"] - yc) / ys
        du = (c["u"] - uc) / us
        c["dist"] = float(np.sqrt(w_price * np.mean(dy**2) + w_vol * np.mean(du**2)))
        c["corr_px"] = float(np.corrcoef(c["y"], yc)[0, 1])
        c["corr_vol"] = float(np.corrcoef(c["u"], uc)[0, 1])
        c["date_start"] = str(pd.Timestamp(dates[c["s"]]).date())
        c["date_end"] = str(pd.Timestamp(dates[c["e"]]).date())

    cands.sort(key=lambda r: r["dist"])

    # 非重叠贪心：间隔 >= H
    def nonoverlap(seq, k, gap=H):
        out = []
        for r in seq:
            if all(abs(r["e"] - q["e"]) >= gap for q in out):
                out.append(r)
            if len(out) >= k:
                break
        return out

    top = nonoverlap(cands, 15, gap=SEP)
    return dict(d=d, close=close, vol=vol, dates=dates, logc=logc, cands=cands, top=top,
                cur=(yc, uc, sd_c), cur_s=cur_s, cur_e=cur_e, n=n)


def _t_cdf(t, df):
    # 不含 scipy 的粗略 t 分布 CDF（正态近似）
    from math import erf, sqrt
    return 0.5 * (1 + erf(t / sqrt(2)))


def summarize(picks):
    fr = np.array([r["fwd_ret"] for r in picks])
    return dict(
        n=len(picks),
        mean=float(fr.mean()),
        median=float(np.median(fr)),
        win=float((fr > 0).mean()),
        p25=float(np.percentile(fr, 25)),
        p75=float(np.percentile(fr, 75)),
        best=float(fr.max()),
        worst=float(fr.min()),
        h1=float(np.mean([r["fwd_h1"] for r in picks])),
        h2=float(np.mean([r["fwd_h2"] for r in picks])),
        fmax=float(np.mean([r["fwd_max"] for r in picks])),
        fmin=float(np.mean([r["fwd_min"] for r in picks])),
        vchg=float(np.mean([r["fwd_vol_chg"] for r in picks])),
        bl=float(np.mean([r["break_low"] for r in picks])),
        bh=float(np.mean([r["break_high"] for r in picks])),
    )


if __name__ == "__main__":
    res = analyse("000001.SH")
    close, dates, cands, top = res["close"], res["dates"], res["cands"], res["top"]
    cur_s, cur_e = res["cur_s"], res["cur_e"]

    print(f"# 上证指数 {pd.Timestamp(dates[cur_s]).date()} ~ {pd.Timestamp(dates[cur_e]).date()}"
          f"  收益 {close[cur_e]/close[cur_s]-1:+.2%}  日波动 {res['cur'][2]:.2%}  候选 {len(cands)}\n")

    print("## top15（非重叠，终点间隔>=40日）")
    print("| # | 时期 | 距离 | 走势ρ | 量能ρ | 该段收益 | 之后20日 | 前10 | 后10 | 最大涨 | 最大跌 | 量能后/窗 | 破窗口低 |")
    print("|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for i, r in enumerate(top, 1):
        print(f"| {i} | {r['date_start']}~{r['date_end']} | {r['dist']:.2f} | {r['corr_px']:+.2f} | {r['corr_vol']:+.2f} "
              f"| {r['win_ret']:+.1%} | **{r['fwd_ret']:+.1%}** | {r['fwd_h1']:+.1%} | {r['fwd_h2']:+.1%} "
              f"| {r['fwd_max']:+.1%} | {r['fwd_min']:+.1%} | {r['fwd_vol_chg']:+.0%} | {'Y' if r['break_low'] else 'n'} |")

    s = summarize(top)
    print(f"\ntop15: 均值 {s['mean']:+.2%} 中位 {s['median']:+.2%} 胜率 {s['win']:.0%} "
          f"p25 {s['p25']:+.2%} p75 {s['p75']:+.2%}")

    # 基线：按时间序非重叠采样
    by_time = sorted(cands, key=lambda r: r["e"])
    base = []
    last = -10**9
    for c in by_time:
        if c["e"] - last >= H:
            base.append(c)
            last = c["e"]
    sb = summarize(base)
    print(f"基线(非重叠 n={sb['n']}): 均值 {sb['mean']:+.2%} 中位 {sb['median']:+.2%} 胜率 {sb['win']:.0%} "
          f"p25 {sb['p25']:+.2%} p75 {sb['p75']:+.2%}")

    print("\n## 分层（非重叠，stride=20）")
    print("| 组 | n | 均值 | 中位 | 胜率 | p25 | p75 | 最大涨 | 最大跌 |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    # 按距离升序贪心去重（间隔>=H），取前 k 个
    for k, name in [(20, "最近20"), (50, "最近50"), (100, "最近100"), (300, "最近300")]:
        picks = []
        for r in cands:  # 已按距离升序
            if all(abs(r["e"] - q["e"]) >= H for q in picks):
                picks.append(r)
            if len(picks) >= k:
                break
        sg = summarize(picks)
        print(f"| {name} | {sg['n']} | {sg['mean']:+.2%} | {sg['median']:+.2%} | {sg['win']:.0%} "
              f"| {sg['p25']:+.2%} | {sg['p75']:+.2%} | {sg['fmax']:+.2%} | {sg['fmin']:+.2%} |")

    # 秩相关：非重叠子样本 距离 vs fwd
    sub = []
    for c in by_time:
        if all(abs(c["e"] - q["e"]) >= H for q in sub):
            sub.append(c)
    x = pd.Series([c["dist"] for c in sub])
    yv = pd.Series([c["fwd_ret"] for c in sub])
    rho = float(x.rank().corr(yv.rank()))
    nn = len(sub)
    # t 近似
    p = float(2 * (1 - _t_cdf(abs(rho) * np.sqrt((nn - 2) / max(1e-9, 1 - rho**2)), nn - 2)))
    print(f"\n距离 vs 之后20日收益 Spearman（非重叠 n={len(sub)}）: rho={rho:+.3f} p={p:.3f}")

    # 分年代
    print("\n## 分年代（top15 中）")
    df_top = pd.DataFrame([{k: v for k, v in r.items() if not isinstance(v, np.ndarray)} for r in top])
    df_top["year"] = pd.to_datetime(df_top["date_end"]).dt.year
    print(df_top.groupby("year")["fwd_ret"].apply(lambda x: ", ".join(f"{v:+.1%}" for v in x)).to_string())

    payload = dict(
        symbol="000001.SH",
        asof=str(pd.Timestamp(dates[cur_e]).date()),
        window=dict(start=str(pd.Timestamp(dates[cur_s]).date()), end=str(pd.Timestamp(dates[cur_e]).date()),
                    ret=float(close[cur_e] / close[cur_s] - 1), sigma=float(res["cur"][2])),
        top=[{k: v for k, v in r.items() if not isinstance(v, np.ndarray)} for r in top],
        top_stats=s, base_stats=sb, spearman=dict(rho=float(rho), p=float(p), n=len(sub)),
    )
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\nsaved {OUT}")
