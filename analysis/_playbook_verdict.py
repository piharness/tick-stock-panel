# -*- coding: utf-8 -*-
"""
「套路裁决」页面的数据产地 —— 三个当前流行套路，用真实数据逐个裁决。

三个套路（当前被传颂的「一招鲜」）：
  1. 情绪温度计（择时开关）：封板率/1进2晋级率/昨日溢价/最高板 四量合成
  2. 量化首板平铺（开源系·西安西大街）：首板平铺 + 次日顶一字 + 快进快出
  3. 北交所 30cm 首板：低位新题材轮动时切 30cm 套利

裁决口径（与 shortline-radar 页面同源：涨停池 + 日K + 龙虎榜席位）：
  - 次日收益 = T+1 开盘 / T 收盘 - 1（毛读数，不含冲击成本）
  - 情绪温度计四量对次日收益的相关系数：r，|r|≤0.07 = 无预测力
  - 量化席位：龙虎榜席位 dept_name 含「开源证券」的买入记录，去重后看次日
  - 北交所：涨停池无样本（254 天=0），改从日K直接识别 change_pct≥29.5% 的 BJ 股

产出 analysis/_playbook_verdict.json，前端常量文件据此写，不硬编码。
"""
import os
import glob
import json
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")


def _date_pool(p):
    return os.path.basename(p).replace("date=", "").replace(".parquet", "")


def _date_kline(p):
    return p.split("date=")[1].split(os.sep)[0]


def limit_pct(sym):
    c = sym.split(".")[0]
    if c.startswith(("300", "301", "688", "689")):
        return 0.20
    if c.startswith(("8", "4", "92", "83", "87", "43")):
        return 0.30
    return 0.10


# ---------- 套路 1：情绪温度计 ----------
def thermometer():
    pool = {}
    for f in sorted(glob.glob(os.path.join(DATA, "limit_up_pool", "date=*.parquet"))):
        pool[_date_pool(f)] = pd.read_parquet(f)
    kfiles = sorted(glob.glob(os.path.join(DATA, "kline_daily_enriched", "date=*", "part.parquet")))
    kmap = {_date_kline(f): f for f in kfiles}
    kdates = sorted(kmap.keys())
    pool_dates = sorted(pool.keys())

    cpx = {}
    for d in pool_dates:
        if d in kmap:
            k = pd.read_parquet(kmap[d])
            cpx[d] = dict(zip(k["symbol"], k["change_pct"]))

    rows = []
    for i, d in enumerate(pool_dates):
        cur = pool[d]
        seal_rate = float((cur["opens"] == 0).mean())
        max_board = int(cur["boards"].max())
        prom_1to2 = np.nan
        if i > 0:
            prev_first = set(pool[pool_dates[i - 1]].loc[pool[pool_dates[i - 1]]["boards"] == 1, "symbol"])
            if prev_first:
                today_b2 = set(cur.loc[cur["boards"] == 2, "symbol"])
                prom_1to2 = float(len(prev_first & today_b2) / len(prev_first))
        non_yz = cur[cur["limit_type"] != "一字板"]
        next_d = pool_dates[i + 1] if i + 1 < len(pool_dates) else None
        premium_next = np.nan
        if next_d in cpx:
            vals = [cpx[next_d].get(s) for s in non_yz["symbol"]]
            vals = [v for v in vals if v is not None and not np.isnan(v)]
            premium_next = float(np.mean(vals)) if vals else np.nan
        rows.append(dict(seal_rate=seal_rate, max_board=max_board, prom_1to2=prom_1to2, premium_next=premium_next))
    d = pd.DataFrame(rows)
    d["premium_today"] = d["premium_next"].shift(1)
    d["ret_fwd"] = d["premium_next"].shift(-1)
    v = d.dropna(subset=["seal_rate", "prom_1to2", "premium_today", "max_board", "ret_fwd"])
    return {
        "n_days": int(len(v)),
        "r_seal_rate": round(float(np.corrcoef(v["seal_rate"], v["ret_fwd"])[0, 1]), 3),
        "r_prom_1to2": round(float(np.corrcoef(v["prom_1to2"], v["ret_fwd"])[0, 1]), 3),
        "r_premium_today": round(float(np.corrcoef(v["premium_today"], v["ret_fwd"])[0, 1]), 3),
        "r_max_board": round(float(np.corrcoef(v["max_board"], v["ret_fwd"])[0, 1]), 3),
    }


# ---------- 套路 2：量化首板平铺（开源系席位） ----------
def quant_seat():
    files = sorted(glob.glob(os.path.join(DATA, "dragon_tiger_seats", "date=*.parquet")))
    kfiles = sorted(glob.glob(os.path.join(DATA, "kline_daily_enriched", "date=*", "part.parquet")))
    kmap = {_date_kline(f): f for f in kfiles}
    kdates = sorted(kmap.keys())

    buys = []
    for f in files:
        d = pd.read_parquet(f)
        kx = d[(d["dept_name"].astype(str).str.contains("开源证券", na=False)) & (d["side"] == "buy")]
        buys.append(kx[["date", "symbol", "buy"]])
    B = pd.concat(buys).sort_values("buy", ascending=False).drop_duplicates(subset=["date", "symbol"])
    recs = []
    for _, r in B.iterrows():
        d = str(r["date"])[:10]
        if d not in kdates:
            continue
        di = kdates.index(d)
        if di + 1 >= len(kdates):
            continue
        nxt = pd.read_parquet(kmap[kdates[di + 1]])
        row = nxt[nxt["symbol"] == r["symbol"]]
        cur = pd.read_parquet(kmap[d])
        crow = cur[cur["symbol"] == r["symbol"]]
        if len(row) == 0 or len(crow) == 0 or crow["close"].values[0] <= 0:
            continue
        recs.append(row["open"].values[0] / crow["close"].values[0] - 1)
    a = np.array(recs)
    return {
        "n": int(len(a)),
        "ret_next_open": round(float(a.mean()) * 100, 2),
        "win": round(float((a > 0).mean()) * 100, 1),
    }


# ---------- 套路 3：北交所 30cm 首板 ----------
def bj_30cm():
    pool = {}
    for f in sorted(glob.glob(os.path.join(DATA, "limit_up_pool", "date=*.parquet"))):
        pool[_date_pool(f)] = pd.read_parquet(f)
    bj_in_pool = 0
    for df in pool.values():
        bj_in_pool += int((df["symbol"].str.split(".").str[1] == "BJ").sum())

    kfiles = sorted(glob.glob(os.path.join(DATA, "kline_daily_enriched", "date=*", "part.parquet")))[-300:]
    recs = []
    for i, f in enumerate(kfiles):
        d = _date_kline(f)
        k = pd.read_parquet(f)
        up30 = k[(k["symbol"].str.split(".").str[1] == "BJ") & (k["change_pct"] >= 0.295)]
        if len(up30) and i + 1 < len(kfiles):
            nxt = pd.read_parquet(kfiles[i + 1])
            no = dict(zip(nxt["symbol"], nxt["open"]))
            for _, r in up30.iterrows():
                if r["symbol"] in no and r["close"] > 0:
                    recs.append(no[r["symbol"]] / r["close"] - 1)
    a = np.array(recs)
    return {
        "pool_bj_days_samples": bj_in_pool,
        "n": int(len(a)),
        "ret_next_open": round(float(a.mean()) * 100, 2),
        "win": round(float((a > 0).mean()) * 100, 1),
    }


def main():
    out = {
        "as_of": "2026-12-04",
        "thermometer": thermometer(),
        "quant_seat": quant_seat(),
        "bj_30cm": bj_30cm(),
    }
    dst = os.path.join(ROOT, "analysis", "_playbook_verdict.json")
    with open(dst, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"\n已写 {dst}")


if __name__ == "__main__":
    main()
