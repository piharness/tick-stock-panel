# -*- coding: utf-8 -*-
"""
温度计择时开关 净成本压力测试
==============================
把「打板一招鲜 / 情绪温度计 vs 证伪」的争论落成可证伪实验。

核心争论(证伪方五点):
  1. 温度计本身是静态公式(60/20/4/0 阈值)
  2. 三把锁(负和/反身性/容量)不因换对象失效
  3. 温度计是后视镜不是望远镜(收盘同期量, 来不及报警)
  4. 阈值跨年份是过拟合(参数漂移)
  5. Motte-and-Bailey 强/弱主张混淆

本脚本用仓库真实数据(254天涨停池 + 全市场日K)裁决其中可证伪的部分:
  - 实验A: 温度计读数(T日收盘)对 T+1 打板净收益有没有预测力?(裁决"后视镜 vs 望远镜")
  - 实验B: 机械择时开关(修复期才打) vs 永远打板, 净成本后的 edge
  - 实验C: 阈值在样本前半 vs 后半是否漂移

口径:
  - 打板买入成本 = T日收盘价(涨停价); T日涨停池票均在涨停价封住
  - 收益 = T+1 的 change_pct(即"昨日涨停今日溢价")
  - 剔除 T 日 limit_type=='一字板'(散户买不进)
  - 净成本: 印花税0.05%(卖出) + 佣金0.02%*2(双向) + 冲击成本, 合计约 0.20%
"""
import os
import glob
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")


def _date_of_pool_path(p):
    return os.path.basename(p).replace("date=", "").replace(".parquet", "")


def _date_of_kline_path(p):
    # p 形如 .../date=2026-12-04/part.parquet
    return p.split("date=")[1].split(os.sep)[0]


def load_pool():
    pool = {}
    for f in sorted(glob.glob(os.path.join(DATA, "limit_up_pool", "date=*.parquet"))):
        pool[_date_of_pool_path(f)] = pd.read_parquet(f)
    return pool


def load_cpx(pool_dates):
    """date -> {symbol -> change_pct}"""
    kfiles = sorted(glob.glob(os.path.join(DATA, "kline_daily_enriched", "date=*", "part.parquet")))
    kdate2path = {_date_of_kline_path(f): f for f in kfiles}
    cpx = {}
    for d in pool_dates:
        if d in kdate2path:
            k = pd.read_parquet(kdate2path[d])
            cpx[d] = dict(zip(k["symbol"], k["change_pct"]))
    return cpx


def premium(sub, cpx_day):
    """等权次日溢价。sub 是涨停池切片, cpx_day 是次日 symbol->change_pct"""
    vals = [cpx_day.get(s) for s in sub["symbol"].tolist()]
    vals = [v for v in vals if v is not None and not np.isnan(v)]
    if not vals:
        return np.nan, 0
    return float(np.mean(vals)), len(vals)


def build_daily(pool, cpx):
    """逐日: 情绪四量 + 次日溢价(可交易口径)"""
    dates = sorted(pool.keys())
    rows = []
    for i, d in enumerate(dates):
        cur = pool[d]
        n = len(cur)
        seal_rate = float((cur["opens"] == 0).mean())
        max_board = int(cur["boards"].max())
        first_board = int((cur["boards"] == 1).sum())
        # 1进2晋级率 = 昨日首板中, 今日仍涨停(在今日涨停池且boards==2)的比例
        prom_1to2 = np.nan
        if i > 0:
            prev_first = set(pool[dates[i - 1]].loc[pool[dates[i - 1]]["boards"] == 1, "symbol"])
            if prev_first:
                today_board2 = set(cur.loc[cur["boards"] == 2, "symbol"])
                prom_1to2 = float(len(prev_first & today_board2) / len(prev_first))
        # 次日溢价(可交易口径, 剔一字板)
        non_yz = cur[cur["limit_type"] != "一字板"]
        next_d = dates[i + 1] if i + 1 < len(dates) else None
        p_tomorrow = np.nan
        n_tomorrow = 0
        if next_d is not None and next_d in cpx:
            p_tomorrow, n_tomorrow = premium(non_yz, cpx[next_d])
        rows.append(dict(
            date=d, n=n, seal_rate=seal_rate, max_board=max_board,
            first_board=first_board, prom_1to2=prom_1to2,
            premium_next=p_tomorrow, n_next=n_tomorrow,
        ))
    return pd.DataFrame(rows)


def main():
    pool = load_pool()
    pool_dates = sorted(pool.keys())
    cpx = load_cpx(pool_dates)
    daily = build_daily(pool, cpx)
    print("=== 逐日情绪指标 + 次日可交易溢价 (尾部) ===")
    cols = ["date", "n", "seal_rate", "max_board", "prom_1to2", "premium_next", "n_next"]
    tail = daily[cols].tail(12).copy()
    tail["seal_rate"] = (tail["seal_rate"] * 100).round(1)
    tail["prom_1to2"] = (tail["prom_1to2"] * 100).round(1)
    tail["premium_next"] = (tail["premium_next"] * 100).round(2)
    print(tail.to_string(index=False))

    daily.to_csv(os.path.join(ROOT, "analysis", "_thermometer_daily.csv"), index=False)
    print("\n已写入 analysis/_thermometer_daily.csv, 共", len(daily), "天")


if __name__ == "__main__":
    main()
