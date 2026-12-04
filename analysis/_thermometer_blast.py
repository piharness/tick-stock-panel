# -*- coding: utf-8 -*-
"""
决定性修正: 炸板幸存者偏差
==========================
涨停池只含"封住"的票, 天然幸存者偏差。真实打板者盘中追涨停,
会买到"炸板票"(盘中触及涨停, 收盘未封住), 这是负收益来源。

修正: 用 kline 判断每日炸板票(high 触及涨停价 但 收盘未封住),
把炸板票并入"打板池", 重算真实期望。
"""
import os
import glob
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")

kfiles = sorted(glob.glob(os.path.join(DATA, "kline_daily_enriched", "date=*", "part.parquet")))
kmap = {f.split("date=")[1].split(os.sep)[0]: f for f in kfiles}
dates = sorted(kmap.keys())

pool = {}
for f in sorted(glob.glob(os.path.join(DATA, "limit_up_pool", "date=*.parquet"))):
    d = os.path.basename(f).replace("date=", "").replace(".parquet", "")
    pool[d] = pd.read_parquet(f)

# 板块涨停幅度
def limit_pct(sym):
    code = sym.split(".")[0]
    if code.startswith(("300", "301", "688", "689")):
        return 0.20
    if code.startswith(("8", "4")):  # 北交所
        return 0.30
    return 0.10

# ST 简化: 用 name 判断, 但 kline 无 name. 先忽略(少量)

# 加载每只票的前收盘: 需要前一日 close. 建 symbol -> 前一日close
# 只对涨停池区间内日期做
pool_dates = sorted(pool.keys())
# 找 kline 中每个 pool_date 的前一交易日
kdates = dates
idx = {d: i for i, d in enumerate(kdates)}

recs = []
for d in pool_dates:
    if d not in idx: continue
    di = idx[d]
    if di == 0: continue
    prev_d = kdates[di - 1]
    cur_k = pd.read_parquet(kmap[d])
    prev_k = pd.read_parquet(kmap[prev_d])
    prev_close = dict(zip(prev_k["symbol"], prev_k["close"]))
    sealed = set(pool[d]["symbol"])
    for _, r in cur_k.iterrows():
        sym = r["symbol"]
        pc = prev_close.get(sym)
        if pc is None or pc <= 0: continue
        lim = limit_pct(sym)
        limit_price = round(pc * (1 + lim), 2)
        touched = r["high"] >= limit_price - 0.001  # 盘中触及涨停
        if not touched: continue
        is_sealed = sym in sealed
        recs.append(dict(date=d, symbol=sym, sealed=is_sealed))

r = pd.DataFrame(recs)
print(f"样本: {len(r)} 只 盘中触及涨停的票\n")

# 炸板率
seal_cnt = r["sealed"].sum()
blast = len(r) - seal_cnt
print(f"=== 封板率口径修正 ===")
print(f"  触及涨停 {len(r)} 只 | 封住 {seal_cnt} | 炸板 {blast} | 炸板率 {blast/len(r)*100:.1f}%")
print()

# 逐日炸板率序列, 看12-03/12-04
daily_seal = r.groupby("date").agg(touched=("sealed", "size"), sealed=("sealed", "sum"))
daily_seal["seal_rate"] = daily_seal["sealed"] / daily_seal["touched"]
daily_seal["blast_rate"] = 1 - daily_seal["seal_rate"]
print("=== 修正后封板率(触及涨停中封住的比例) 尾部 ===")
print((daily_seal.tail(8).assign(seal_rate=(daily_seal["seal_rate"]*100).round(1))[["touched","sealed","seal_rate"]]).to_string())
print()

# 炸板票的次日表现(炸板者 T日以涨停价附近买入 -> T+1开盘/收盘)
# 炸板票的"买入价"更复杂, 先看炸板票 T+1 相对 T日close 的表现
blast_syms_by_date = {}
for d, g in r[~r["sealed"]].groupby("date"):
    blast_syms_by_date[d] = set(g["symbol"])

# 炸板票 T+1 开盘溢价
blast_recs = []
for d in pool_dates:
    if d not in blast_syms_by_date: continue
    di = idx.get(d)
    if di is None or di + 1 >= len(kdates): continue
    next_d = kdates[di + 1]
    nxt = pd.read_parquet(kmap[next_d])
    cur = pd.read_parquet(kmap[d])
    nxt_o = dict(zip(nxt["symbol"], nxt["open"]))
    cur_c = dict(zip(cur["symbol"], cur["close"]))
    for sym in blast_syms_by_date[d]:
        if sym in nxt_o and sym in cur_c and cur_c[sym] > 0:
            blast_recs.append(nxt_o[sym] / cur_c[sym] - 1)
br = np.array(blast_recs)
print(f"=== 炸板票 T+1开盘表现 (炸板者真实下场) ===")
print(f"  n={len(br)}  日均 {br.mean()*100:+.2f}%  中位 {np.median(br)*100:+.2f}%  胜率 {(br>0).mean()*100:.1f}%")
print()
print("  若炸板票显著负收益, 则'散户盘中追涨停'整体负期望 -> 负和游戏成立的真正机制")
print("  是幸存者偏差(封住者被高估), 而非'打板这个动作本身'。")
