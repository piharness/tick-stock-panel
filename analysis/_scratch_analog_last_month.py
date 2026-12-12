"""Scratch v3: 最近一个月大盘形态历史类比（走势 + 量能，21 日窗口），多指数。

用法:
    python analysis/_scratch_analog_last_month.py                 # 沪深300 + 中证500
    python analysis/_scratch_analog_last_month.py 000001.SH        # 指定
    python analysis/_scratch_analog_last_month.py 000300.SH 000905.SH 000001.SH

方法
  - 价格通道：窗口内 log 累计收益路径，除以窗口日波动 σ（跨时代可比）
  - 量能通道：log(V / MA20(V)) 的窗口路径（量比，无量纲）
  - 距离：两通道各用全样本 std 归一后加权 RMSE，权重 0.65 / 0.35
  - 排除：候选终点距当前 < 63 交易日；入选期终点间隔 >= 40 交易日
  - 之后一个月 = 20 交易日
  - 稳健性：震荡月条件基线、非重叠采样下的 Spearman、多指数交叉

输出：data/.scratch/analog/lastmonth_analog_<sym>.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUTDIR = ROOT / "data" / ".scratch" / "analog"

L, H = 21, 20
START = "1997-01-01"
EMBARGO = 63
SEP = 40

NAME = {
    "000001.SH": "上证指数",
    "000300.SH": "沪深300",
    "000905.SH": "中证500",
    "000852.SH": "中证1000",
    "399006.SZ": "创业板指",
}


def load(sym: str) -> pd.DataFrame:
    d = pd.read_parquet(IDX / f"{sym}.parquet")
    d["date"] = pd.to_datetime(d["date"])
    d = d.sort_values("date").reset_index(drop=True)
    return d[d["date"] >= START].reset_index(drop=True)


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
    close = d["close"].to_numpy(float)
    vol = d["volume"].to_numpy(float)
    dates = d["date"].to_numpy()
    logc = np.log(close)
    vs = pd.Series(vol)
    u_all = np.log(vs / vs.rolling(20).mean()).to_numpy()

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
        fwd_seg = close[e + 1 : e + H + 1]
        win_seg = close[s : e + 1]
        cands.append(
            dict(
                e=e, s=s, y=y, u=u, sd=sd,
                fwd_ret=float(close[e + H] / close[e] - 1),
                fwd_max=float(fwd_seg.max() / close[e] - 1),
                fwd_min=float(fwd_seg.min() / close[e] - 1),
                fwd_h1=float(close[e + 10] / close[e] - 1),
                fwd_h2=float(close[e + H] / close[e + 10] - 1),
                win_ret=float(close[e] / close[s] - 1),
                win_vol_chg=(float(np.nanmean(vol[s : e + 1]) / np.nanmean(vol[max(0, s - 20) : s]) - 1)
                             if np.nanmean(vol[max(0, s - 20) : s]) > 0 else 0.0),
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
    top = []
    for r in cands:
        if all(abs(r["e"] - q["e"]) >= SEP for q in top):
            top.append(r)
        if len(top) >= 15:
            break

    return dict(d=d, close=close, vol=vol, dates=dates, logc=logc, cands=cands, top=top,
                cur=(yc, uc, sd_c), cur_s=cur_s, cur_e=cur_e, n=n)


def _erf(x):
    from math import erf
    return erf(x)


def nonover(seq, gap=H):
    out, last = [], -10**9
    for c in seq:
        if c["e"] - last >= gap:
            out.append(c)
            last = c["e"]
    return out


def summarize(picks) -> dict:
    fr = np.array([r["fwd_ret"] for r in picks])
    return dict(
        n=len(picks), mean=float(fr.mean()), median=float(np.median(fr)),
        win=float((fr > 0).mean()), p25=float(np.percentile(fr, 25)), p75=float(np.percentile(fr, 75)),
        best=float(fr.max()), worst=float(fr.min()),
        h1=float(np.mean([r["fwd_h1"] for r in picks])),
        h2=float(np.mean([r["fwd_h2"] for r in picks])),
        fmax=float(np.mean([r["fwd_max"] for r in picks])),
        fmin=float(np.mean([r["fwd_min"] for r in picks])),
        vchg=float(np.mean([r["fwd_vol_chg"] for r in picks])),
        bl=float(np.mean([r["break_low"] for r in picks])),
        bh=float(np.mean([r["break_high"] for r in picks])),
    )


def report(sym: str, w_price=0.65, w_vol=0.35):
    res = analyse(sym, w_price, w_vol)
    close, dates, cands, top = res["close"], res["dates"], res["cands"], res["top"]
    cur_s, cur_e = res["cur_s"], res["cur_e"]
    win = close[cur_s : cur_e + 1]
    name = NAME.get(sym, sym)

    print(f"\n{'='*104}")
    print(f"## {name} {sym}  {pd.Timestamp(dates[cur_s]).date()} ~ {pd.Timestamp(dates[cur_e]).date()}"
          f"  ({res['n']} 条日线，起点 {pd.Timestamp(dates[0]).date()})")
    print(f"窗口收益 {close[cur_e]/close[cur_s]-1:+.2%}  日波动 {res['cur'][2]:.2%}"
          f"  区间 {win.min():.0f}~{win.max():.0f}  候选 {len(cands)}")

    print("\n| # | 时期 | 距离 | 走势ρ | 量能ρ | 该段收益 | 之后20日 | 前10 | 后10 | 最大涨 | 最大跌 | 量能后/窗 |")
    print("|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for i, r in enumerate(top, 1):
        print(f"| {i} | {r['date_start'][2:]}~{r['date_end'][2:]} | {r['dist']:.2f} | {r['corr_px']:+.2f} | {r['corr_vol']:+.2f} "
              f"| {r['win_ret']:+.1%} | **{r['fwd_ret']:+.1%}** | {r['fwd_h1']:+.1%} | {r['fwd_h2']:+.1%} "
              f"| {r['fwd_max']:+.1%} | {r['fwd_min']:+.1%} | {r['fwd_vol_chg']:+.0%} |")

    st = summarize(top)
    print(f"\ntop15: 均值 {st['mean']:+.2%} 中位 {st['median']:+.2%} 胜率 {st['win']:.0%} "
          f"p25 {st['p25']:+.2%} p75 {st['p75']:+.2%}")

    by_time = sorted(cands, key=lambda r: r["e"])
    base = nonover(by_time)
    sb = summarize(base)
    cond = nonover(sorted([c for c in cands if abs(c["win_ret"]) < 0.02], key=lambda r: r["e"]))
    sc = summarize(cond)

    print(f"无条件基线 n={sb['n']}: 均值 {sb['mean']:+.2%} 中位 {sb['median']:+.2%} 胜率 {sb['win']:.0%}")
    print(f"震荡月(|ret|<2%) n={sc['n']}: 均值 {sc['mean']:+.2%} 中位 {sc['median']:+.2%} 胜率 {sc['win']:.0%}")
    print(f"破窗口低 top15 {st['bl']:.0%} vs 基线 {sb['bl']:.0%}；"
          f"创窗口高 top15 {st['bh']:.0%} vs 基线 {sb['bh']:.0%}")

    x = pd.Series([c["dist"] for c in base])
    yv = pd.Series([c["fwd_ret"] for c in base])
    rho = float(x.rank().corr(yv.rank()))
    nn = len(base)
    z = rho * np.sqrt(max(1, nn - 1))
    pv = float(2 * 0.5 * (1 - _erf(abs(z) / np.sqrt(2))))
    print(f"距离 vs 之后20日 Spearman(n={nn}): rho={rho:+.3f}  p≈{pv:.3f}")

    payload = dict(
        symbol=sym, name=name, asof=str(pd.Timestamp(dates[cur_e]).date()),
        window=dict(start=str(pd.Timestamp(dates[cur_s]).date()), end=str(pd.Timestamp(dates[cur_e]).date()),
                    ret=float(close[cur_e] / close[cur_s] - 1), sigma=float(res["cur"][2]),
                    low=float(win.min()), high=float(win.max())),
        top=[{k: v for k, v in r.items() if not isinstance(v, np.ndarray)} for r in top],
        top_stats=st, base_stats=sb, cond_stats=sc, spearman=dict(rho=rho, n=len(base)),
    )
    (OUTDIR / f"lastmonth_analog_{sym.replace('.', '_')}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return payload


if __name__ == "__main__":
    syms = sys.argv[1:] or ["000300.SH", "000905.SH"]
    out = {}
    for s in syms:
        out[s] = report(s)

    if len(syms) > 1:
        print(f"\n{'='*104}")
        print("## 多指数交叉：top10 日期重合")
        for i, s in enumerate(syms):
            for t in syms[i + 1 :]:
                a = {r["date_end"] for r in out[s]["top"][:10]}
                b = {r["date_end"] for r in out[t]["top"][:10]}
                print(f"  {NAME.get(s,s)} ∩ {NAME.get(t,t)} = {len(a & b)}/10  {sorted(a & b)}")
