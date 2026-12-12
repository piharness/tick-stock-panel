"""Scratch: 牛熊轮回生命周期采样（替代固定 21 日窗口匹配）。

用户的框架：市场自我迭代，一次「全面牛 → 熊 → 全面牛」是一个生命周期；
每轮时长不一，但阶段轮转在加快。所以不该拿「最近 21 天的形状」去找历史，
而该把当前定位到「生命周期第几个月、距底多少、距顶多少」，再找同阶段的时期。

方法
  1. ZigZag(25%) 在上证收盘价上找转折点（1996 起，涨跌停制度后）
  2. 每个 L→H→L 为一个完整轮回；上涨 ≥50% 且 ≥4 个月的算「全面牛」
  3. 把每个轮回按「距底月数」对齐，看价格倍数路径（生命周期曲线）
  4. 当前周期：2024-02-05 L → 2026-05-13 H → 至今，定位到第几个月、回撤多少
  5. 历史「顶部后 T 个月」的收益，按 T 对齐比较
  6. 加速检验：上涨月数 / 下跌月数 / 顶部后 3 个月跌幅 的时间趋势
  7. 中证500 同窗口涨幅，用来区分全面牛与结构性行情
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "analog" / "lifecycle.json"


def load(sym):
    d = pd.read_parquet(IDX / f"{sym}.parquet")
    d["date"] = pd.to_datetime(d["date"])
    d = d.sort_values("date").reset_index(drop=True)
    return d[d["date"] >= "1996-01-01"].reset_index(drop=True)


def zigzag(c, thr=0.25):
    """未定方向时同时跟最高与最低。只跟一个 ext 会让「从底部起涨」读成先跌后涨：
    从 100 涨到 200 的过程里 ext 每天被抬高，c > ext*1.25 永远不成立。"""
    piv, trend, ext_i, ext = [], 0, 0, c[0]
    lo = hi = float(c[0])
    lo_i = hi_i = 0
    for i in range(1, len(c)):
        if trend == 0:
            if c[i] > lo * (1 + thr):
                piv.append((lo_i, "L", lo))
                trend, ext_i, ext = 1, i, c[i]
            elif c[i] < hi * (1 - thr):
                piv.append((hi_i, "H", hi))
                trend, ext_i, ext = -1, i, c[i]
            else:
                if c[i] < lo:
                    lo, lo_i = c[i], i
                if c[i] > hi:
                    hi, hi_i = c[i], i
        elif trend == 1:
            if c[i] > ext:
                ext, ext_i = c[i], i
            elif c[i] < ext * (1 - thr):
                piv.append((ext_i, "H", ext))
                trend, ext_i, ext = -1, i, c[i]
        else:
            if c[i] < ext:
                ext, ext_i = c[i], i
            elif c[i] > ext * (1 + thr):
                piv.append((ext_i, "L", ext))
                trend, ext_i, ext = 1, i, c[i]
    piv.append((ext_i, "H" if trend == 1 else "L", ext))
    return piv


def month_diff(a, b):
    return float((b - a) / np.timedelta64(1, "D")) / 30.4375


def main(sym="000001.SH", peer="000905.SH"):
    su = load(sym)
    zz = load(peer)
    c = su["close"].to_numpy()
    dates = su["date"].to_numpy()
    piv = zigzag(c, 0.25)

    zc = zz["close"].to_numpy()
    zd = zz["date"].to_numpy()

    zdd = zd.astype("datetime64[D]")

    def zz_ret(d0, d1):
        i0 = np.searchsorted(zdd, np.datetime64(pd.Timestamp(d0), "D"))
        i1 = np.searchsorted(zdd, np.datetime64(pd.Timestamp(d1), "D"), side="right") - 1
        if i0 >= len(zc) or i1 < 0 or i1 < i0:
            return np.nan
        return float(zc[i1] / zc[i0] - 1)

    cycles = []
    for k in range(len(piv) - 2):
        a, b, e = piv[k], piv[k + 1], piv[k + 2]
        if a[1] != "L" or b[1] != "H" or e[1] != "L":
            continue
        d0, d1, d2 = pd.Timestamp(dates[a[0]]), pd.Timestamp(dates[b[0]]), pd.Timestamp(dates[e[0]])
        up_m = month_diff(d0, d1)
        dn_m = month_diff(d1, d2)
        cycles.append(dict(
            low=str(pd.Timestamp(d0).date()), high=str(pd.Timestamp(d1).date()),
            low2=str(pd.Timestamp(d2).date()), low_px=a[2], high_px=b[2], low2_px=e[2],
            up_ret=b[2] / a[2] - 1, dn_ret=e[2] / b[2] - 1,
            up_m=float(up_m), dn_m=float(dn_m), total_m=float(up_m + dn_m),
            zz500_up=zz_ret(d0, d1), zz500_dn=zz_ret(d1, d2),
            up_speed=float((b[2] / a[2] - 1) / up_m * 100),
            dn_speed=float((e[2] / b[2] - 1) / dn_m * 100),
        ))

    print("## 全部 L→H→L 轮回")
    print("| 底 | 顶 | 下一个底 | 上涨月 | 上涨 | 下跌月 | 下跌 | 上涨速度%/月 | 下跌速度%/月 | 中证500同期涨 |")
    print("|---|---|---|---:|---:|---:|---:|---:|---:|---:|")
    for x in cycles:
        print(f"| {x['low']} | {x['high']} | {x['low2']} | {x['up_m']:.0f} | {x['up_ret']:+.0%} | {x['dn_m']:.0f} | "
              f"{x['dn_ret']:+.0%} | {x['up_speed']:+.1f} | {x['dn_speed']:+.1f} | {x['zz500_up']:+.0%} |")

    # 未完成周期
    last_low, last_high = piv[-2], piv[-1]
    d0, d1 = pd.Timestamp(dates[last_low[0]]), pd.Timestamp(dates[last_high[0]])
    dnow, pnow = pd.Timestamp(dates[-1]), c[-1]
    cur = dict(
        low=str(pd.Timestamp(d0).date()), high=str(pd.Timestamp(d1).date()),
        now=str(pd.Timestamp(dnow).date()), low_px=last_low[2], high_px=last_high[2], now_px=float(pnow),
        up_m=float(month_diff(d0, d1)), up_ret=float(last_high[2] / last_low[2] - 1),
        since_top_m=float(month_diff(d1, dnow)), ddown=float(pnow / last_high[2] - 1),
        zz500_up=zz_ret(d0, d1), zz500_since_top=zz_ret(d1, dnow),
    )
    print(f"\n## 当前周期（未完成）")
    print(f"底 {cur['low']} {cur['low_px']:.0f} → 顶 {cur['high']} {cur['high_px']:.0f}"
          f"（{cur['up_m']:.1f} 个月，{cur['up_ret']:+.1%}，中证500 {cur['zz500_up']:+.0%}）")
    print(f"至今 {cur['now']} {cur['now_px']:.0f}：距顶 {cur['since_top_m']:.1f} 个月，{cur['ddown']:+.1%}，"
          f"中证500 同期 {cur['zz500_since_top']:+.0%}")
    print(f"当前距底 {month_diff(d0, dnow):.1f} 个月，累计 {cur['now_px']/cur['low_px']-1:+.1%}")

    # 顶部之后 T 个月
    print("\n## 每轮顶部之后（从顶部收盘算）")
    print("| 顶部 | T+1M | T+3M | T+6M | T+12M | 到下一底 | 底部月数 |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    tops = [x for x in cycles if x["up_ret"] >= 0.50]
    for x in tops:
        # side="right"-1 才落在顶部当天；默认 side 已经是该日，再 -1 会变成前一日
        i1 = np.searchsorted(dates, np.datetime64(x["high"]), side="right") - 1
        row = [x["high"]]
        for m in (1, 3, 6, 12):
            j = i1 + int(round(m * 21))
            row.append(f"{c[min(j, len(c)-1)]/c[i1]-1:+.1%}" if j < len(c) else "—")
        row.append(f"{x['dn_ret']:+.1%}")
        row.append(f"{x['dn_m']:.0f}")
        print("| " + " | ".join(str(v) for v in row) + " |")

    # 加速检验
    print("\n## 轮转加速检验（只取上涨>=50%的全面牛）")
    print("| 顶 | 上涨月 | 顶部后3月跌幅 | 下跌月 | 下跌幅度 | 下跌速度%/月 |")
    print("|---|---:|---:|---:|---:|---:|")
    for x in tops:
        # side="right"-1 才落在顶部当天；默认 side 已经是该日，再 -1 会变成前一日
        i1 = np.searchsorted(dates, np.datetime64(x["high"]), side="right") - 1
        j = i1 + 63
        d3 = c[min(j, len(c) - 1)] / c[i1] - 1
        print(f"| {x['high']} | {x['up_m']:.0f} | {d3:+.0%} | {x['dn_m']:.0f} | {x['dn_ret']:+.0%} | {x['dn_speed']:+.1f} |")

    # 生命周期曲线数据（距底月数 vs 价格倍数）
    curves = []
    for x in cycles:
        dd = dates.astype("datetime64[D]")
        i0 = np.searchsorted(dd, np.datetime64(pd.Timestamp(x["low"]), "D"))
        i2 = np.searchsorted(dd, np.datetime64(pd.Timestamp(x["low2"]), "D"), side="right") - 1
        seg = c[i0 : i2 + 1]
        t = (dates[i0 : i2 + 1] - dates[i0]).astype("timedelta64[D]").astype(int) / 30.4375
        curves.append(dict(label=f"{x['low'][:7]}→{x['low2'][:7]}", up=f"{x['up_ret']:+.0%}",
                           dn=f"{x['dn_ret']:+.0%}", bull=bool(x["up_ret"] >= 0.50),
                           t=[round(float(v), 2) for v in t[::3]],
                           m=[round(float(v), 4) for v in (seg / seg[0])[::3]]))
    i0 = np.searchsorted(dates.astype("datetime64[D]"), np.datetime64(pd.Timestamp(cur["low"]), "D"))
    t = (dates[i0:] - dates[i0]).astype("timedelta64[D]").astype(int) / 30.4375
    seg = c[i0:]
    curves.append(dict(label="2024-02→今", up=f"{cur['up_ret']:+.0%}", dn=f"{cur['ddown']:+.0%}",
                       bull=True, current=True,
                       t=[round(float(v), 2) for v in t[::3]],
                       m=[round(float(v), 4) for v in (seg / seg[0])[::3]]))

    OUT.write_text(json.dumps(dict(cycles=cycles, current=cur, curves=curves), ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print(f"\nsaved {OUT}")


if __name__ == "__main__":
    import sys
    main(*(sys.argv[1:3] or ["000001.SH", "000905.SH"]))
