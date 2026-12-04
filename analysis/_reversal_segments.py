# -*- coding: utf-8 -*-
"""
二次翘板精确识别 (5min 数据)
============================
日K只能判断"触及跌停+收盘是否封死", 无法数"封死→撬开→再封死→再撬开"的次数。

用 5min 数据对"触及跌停"的票数封死时段(segments):
  - 一次封死(segments=1): 跌停封死后被撬开, 未再封死
  - 二次翘板(segments>=2): 封死→撬开→再封死→再撬开 (战法真正的买点)

关键可成交性区分:
  - 秒触(瞬间触及跌停, 封死bar数极少): 你的跌停买单可能排不到
  - 真封死(封死持续多个bar): 跌停封单被吃掉时你排得到
"""
import os
import glob
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
COST = 0.002


def limit_pct(sym):
    c = sym.split(".")[0]
    if c.startswith(("300", "301", "688", "689")):
        return 0.20
    if c.startswith(("8", "4")):
        return 0.30
    return 0.10


def main():
    files = sorted(glob.glob(os.path.join(DATA, "kline_daily_enriched", "date=*", "part.parquet")))
    files = files[-300:]
    dates = [f.split("date=")[1].split(os.sep)[0] for f in files]
    m5_dates = {f.split("date=")[1].split(os.sep)[0]: f
                for f in sorted(glob.glob(os.path.join(DATA, "kline_5min", "date=*", "part.parquet")))}

    # 1. 先用日K筛出触及跌停的 (date, symbol, limit_price, 次日开盘)
    hits = []
    daily_frames = {}
    for i, d in enumerate(dates):
        if d not in m5_dates:
            continue
        daily_frames[d] = pd.read_parquet(files[i])
    for i in range(1, len(dates) - 1):
        if dates[i] not in m5_dates:
            continue
        prev = daily_frames[dates[i - 1]]
        cur = daily_frames[dates[i]]
        nxt = daily_frames[dates[i + 1]]
        m = cur.merge(prev[["symbol", "close"]], on="symbol", suffixes=("", "_prev"))
        m = m.merge(nxt[["symbol", "open"]], on="symbol", suffixes=("", "_next"))
        lim = np.where(m["symbol"].str.split(".").str[0].str.startswith(("300", "301", "688", "689")), 0.20, 0.10)
        lim = np.where(m["symbol"].str.split(".").str[0].str.startswith(("8", "4")), 0.30, lim)
        m["limit_price"] = (m["close_prev"] * (1 - lim)).round(2)
        t = m[m["low"] <= m["limit_price"] + 0.001]
        for _, r in t.iterrows():
            hits.append(dict(date=dates[i], symbol=r["symbol"], limit_price=r["limit_price"],
                             ret_next=r["open_next"] / r["limit_price"] - 1,
                             limit_downs=r["consecutive_limit_downs"]))
    H = pd.DataFrame(hits)
    print(f"触及跌停: {len(H)} 只, 覆盖 {H['date'].nunique()} 交易日\n")

    # 2. 对每只触及跌停票读 5min, 数封死时段数 + 封死bar数
    seg_rows = []
    for d, grp in H.groupby("date"):
        m5 = pd.read_parquet(m5_dates[d]).sort_values("datetime")
        for _, h in grp.iterrows():
            sym = h["symbol"]
            g = m5[m5["symbol"] == sym]
            if len(g) == 0:
                continue
            lp = h["limit_price"]
            at_limit = g["close"] <= lp + 0.001
            segments = 0
            prev_at = False
            for a in at_limit.values:
                if a and not prev_at:
                    segments += 1
                prev_at = a
            seg_rows.append(dict(date=d, symbol=sym, segments=segments,
                                 sealed_bars=int(at_limit.sum()),
                                 ret_next=h["ret_next"], limit_downs=h["limit_downs"]))
    S = pd.DataFrame(seg_rows)
    print(f"成功读取 5min 的样本: {len(S)} 只\n")

    # 3. 按封死时段数分组
    print("=== 封死时段数(segments) vs 次日收益 ===")
    for seg in [0, 1, 2, 3]:
        sub = S[S["segments"] == seg]
        if len(sub) < 5:
            continue
        print(f"  封死{seg}次: n={len(sub):5d}  日均 {sub['ret_next'].mean()*100:+6.2f}%  "
              f"净 {(sub['ret_next']-COST).mean()*100:+6.2f}%  胜率 {(sub['ret_next']>0).mean()*100:5.1f}%")
    print()

    # 4. 二次翘板(segments>=2) 且收盘未封死(需要收盘价>跌停价, 即最后一次被撬开)
    # 用日K sealed 判定补上: 这里用 ret_next 已经隐含次日, 直接看 segments>=2 的整体
    sub2 = S[S["segments"] >= 2]
    print(f"=== 二次翘板(封死>=2次) 整体 ===")
    print(f"  n={len(sub2)}  日均 {sub2['ret_next'].mean()*100:+.2f}%  净 {(sub2['ret_next']-COST).mean()*100:+.2f}%  "
          f"胜率 {(sub2['ret_next']>0).mean()*100:.1f}%")
    # 对比: 秒触(segments=0, 即5min bar内low触及但close未在跌停, 瞬间插针)
    sub0 = S[S["segments"] == 0]
    print(f"=== 秒触(segments=0, 瞬间插针, 买单难成交) ===")
    print(f"  n={len(sub0)}  日均 {sub0['ret_next'].mean()*100:+.2f}%  胜率 {(sub0['ret_next']>0).mean()*100:.1f}%")
    print()

    # 5. 封死bar数(封单厚度/封死时长) 分组
    print("=== 封死bar数(跌停封死时长) vs 次日收益 (segments>=1) ===")
    s1 = S[S["segments"] >= 1]
    s1["bars_bin"] = pd.cut(s1["sealed_bars"], [0, 2, 5, 15, 100], labels=["1-2bar", "3-5bar", "6-15bar", ">15bar"])
    g = s1.groupby("bars_bin", observed=True).agg(n=("ret_next", "size"), prem=("ret_next", "mean"))
    print(g.assign(prem=(g["prem"] * 100).round(2)).to_string())
    print()

    S.to_csv(os.path.join(ROOT, "analysis", "_reversal_segments.csv"), index=False)
    print("已写 analysis/_reversal_segments.csv")


if __name__ == "__main__":
    main()
