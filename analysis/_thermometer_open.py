# -*- coding: utf-8 -*-
"""
最终口径修正 + 真正变量识别
============================
1. 打板者真实退出 = T+1 开盘价 (打板盈利模式是"T日涨停买, T+1早盘卖"),
   不是 T+1 收盘价。用 T+1 open / T close - 1 重算。
2. 检验: 决定打板收益的到底是"情绪四量"(双方争论焦点) 还是"板型结构"(一字板占比)?
   用一字板占比 vs 情绪四量, 分别看它们对"当日打板次日收益"的解释力。
"""
import os
import glob
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")

pool = {}
for f in sorted(glob.glob(os.path.join(DATA, "limit_up_pool", "date=*.parquet"))):
    d = os.path.basename(f).replace("date=", "").replace(".parquet", "")
    pool[d] = pd.read_parquet(f)
dates = sorted(pool.keys())

kfiles = sorted(glob.glob(os.path.join(DATA, "kline_daily_enriched", "date=*", "part.parquet")))
kmap = {f.split("date=")[1].split(os.sep)[0]: f for f in kfiles}

# 载入 kline 的 open/close: date -> symbol -> (open, close, prev_close即昨close)
def load_ohlc(d):
    if d not in kmap: return {}
    k = pd.read_parquet(kmap[d])
    return dict(zip(k["symbol"], zip(k["open"], k["close"])))

# 逐日: 当日打板收益(次日开盘退出) 等权
daily = []
for i, d in enumerate(dates):
    if i + 1 >= len(dates): break
    cur = pool[d]
    nxt = load_ohlc(dates[i + 1])
    if not nxt: continue
    # T日收盘价 = 涨停价, 近似用 T日 close 取当日kline; 但涨停池票收盘=涨停价, 直接用 T+1 open / T close
    # 需要 T 日 close。涨停价 = round(前收*(1+限幅)), 用当日 change_pct 反推 close 更稳: 直接载 T 日 close
    curk = load_ohlc(d)
    gains = []
    for _, r in cur.iterrows():
        sym = r["symbol"]
        if sym not in nxt or sym not in curk: continue
        t_close = curk[sym][1]      # T日收盘(涨停价)
        t1_open = nxt[sym][0]       # T+1开盘
        if t_close <= 0: continue
        gains.append(t1_open / t_close - 1)
    if gains:
        yz_ratio = (cur["limit_type"] == "一字板").mean()
        seal_rate = (cur["opens"] == 0).mean()
        max_board = cur["boards"].max()
        daily.append(dict(
            date=d, n=len(gains), gain_open=float(np.mean(gains)),
            yz_ratio=yz_ratio, seal_rate=seal_rate, max_board=int(max_board),
        ))
dd = pd.DataFrame(daily)
print(f"样本 {len(dd)} 天\n")

# 打板真实收益(次日开盘退出) 的分布
print("=== 打板真实收益: T日涨停买, T+1开盘卖 (等权, 未剔一字) ===")
print(f"  日均 {dd['gain_open'].mean()*100:+.2f}%  中位 {dd['gain_open'].median()*100:+.2f}%  胜率 {(dd['gain_open']>0).mean()*100:.1f}%")
print(f"  累计 {dd['gain_open'].sum()*100:+.2f}%  标准差 {dd['gain_open'].std()*100:.2f}%")
print()

# 剔一字板(散户可买部分)
dd_nonyz = daily_nonyz = []
pool2 = pool
for i, d in enumerate(dates):
    if i + 1 >= len(dates): break
    cur = pool[d][pool[d]["limit_type"] != "一字板"]
    nxt = load_ohlc(dates[i + 1]); curk = load_ohlc(d)
    if not nxt or not curk: continue
    gains = []
    for _, r in cur.iterrows():
        sym = r["symbol"]
        if sym not in nxt or sym not in curk: continue
        t_close = curk[sym][1]; t1_open = nxt[sym][0]
        if t_close <= 0: continue
        gains.append(t1_open / t_close - 1)
    if gains:
        daily_nonyz.append(float(np.mean(gains)))
dn = np.array(daily_nonyz)
print("=== 散户可买部分(剔一字板) 次日开盘退出 ===")
print(f"  日均 {dn.mean()*100:+.2f}%  胜率 {(dn>0).mean()*100:.1f}%  累计 {dn.sum()*100:+.2f}%")
print()

# 关键: 情绪四量 vs 一字板占比, 谁解释"次日开盘收益"?
dd["premium_today"] = dd["gain_open"].shift(1)  # 昨日涨停今日溢价(开盘口径)
dd = dd.dropna().reset_index(drop=True)
y = dd["gain_open"]
print("=== 谁决定打板次日收益? (相关系数 vs 次日开盘收益) ===")
for feat in ["seal_rate", "max_board", "premium_today", "yz_ratio"]:
    c = np.corrcoef(dd[feat], y)[0, 1]
    print(f"  {feat:16s} r = {c:+.3f}")
print()
print("  解读: yz_ratio(一字板占比) 若显著强于情绪四量, 则真正决定打板收益的是")
print("        '板型结构'(多少一字板锁定了买不进的高溢价), 而非情绪周期位置。")
