# -*- coding: utf-8 -*-
"""第七步：综合证伪检验（市场中性、可成交性、定义敏感性、持有期）"""
from __future__ import annotations

import glob
import os

import duckdb
import numpy as np
import pandas as pd

con = duckdb.connect()
con.execute("SET threads=3")
dirs = sorted(d for d in glob.glob("data/kline_5min/date=*") if os.path.isdir(d) and d.split("=")[-1] >= "2025-11-01")
files = [f"{d}/*.parquet" for d in dirs]

# 全市场同日 t0（开盘->收盘）中位数，做市场中性基准
con.execute(f"""
CREATE OR REPLACE TABLE m5 AS
SELECT symbol, date::DATE AS d,
  count(*) AS nbar,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN open  END) AS o935,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN close END) AS c935,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN amount END) AS a935,
  max(CASE WHEN strftime(datetime,'%H:%M')='10:00' THEN close END) AS c1000,
  max(CASE WHEN strftime(datetime,'%H:%M')='10:00' THEN amount END) AS a1000,
  max(CASE WHEN strftime(datetime,'%H:%M')='15:00' THEN close END) AS c1500,
  sum(amount) AS amt_day, sum(volume) AS vol_day
FROM read_parquet({files!r}) GROUP BY 1,2
""")
con.execute("""
CREATE OR REPLACE TABLE mk AS
SELECT d, median(c1500/o935-1) AS mk_t0, count(*) AS mk_n
FROM m5 WHERE nbar>=40 AND o935>0 GROUP BY 1
""")

df = pd.read_parquet(".pytest_tmp/rotten/micro5.parquet")
df["d"] = pd.to_datetime(df["d"])
mk = con.execute("SELECT d, mk_t0 FROM mk").df()
mk["d"] = pd.to_datetime(mk["d"])
df = df.merge(mk, on="d", how="left")
df["ex_t0"] = df.t0 - df.mk_t0
df["ym"] = df.d.dt.to_period("M").astype(str)
df["half"] = np.where(df.d < pd.Timestamp("2026-06-01"), "H1(2025.11-2026.05)", "H2(2026.06-2026.12)")
df.to_parquet(".pytest_tmp/rotten/final.parquet", index=False)

FEE = 0.0015
r = df[df.is_rotten & df.gap.notna() & (df.nbar >= 40)].copy()
h = df[df.is_hard & df.gap.notna() & (df.nbar >= 40)].copy()


def S(s, name, fee=FEE):
    s = (s - fee).dropna()
    return dict(sig=name, n=len(s), 均值=round(s.mean() * 100, 2), 中位=round(s.median() * 100, 2),
                胜率=round((s > 0).mean() * 100, 1), 波动=round(s.std() * 100, 2),
                夏普=round(s.mean() / s.std() * np.sqrt(250), 2) if s.std() else np.nan)


print("=== A. 基础对照：烂板 vs 硬板（开盘买->今收，已扣 0.15%）===")
base = pd.DataFrame([
    S(r.t0, "烂板 全部"),
    S(r[r.gap <= 0].t0, "烂板 低开"),
    S(r[r.gap <= -0.01].t0, "烂板 低开<=-1%"),
    S(r[r.gap <= -0.02].t0, "烂板 低开<=-2%"),
    S(r[r.gap <= -0.03].t0, "烂板 低开<=-3%"),
    S(r[r.gap > 0.01].t0, "烂板 高开>1%"),
    S(h.t0, "硬板 全部"),
    S(h[h.gap <= -0.01].t0, "硬板 低开<=-1%"),
    S(h[h.gap <= -0.03].t0, "硬板 低开<=-3%"),
])
print(base.to_string(index=False))

print("\n=== B. 市场中性（减同日全市场等权 t0 中位）===")
neutral = pd.DataFrame([
    S(r.ex_t0, "烂板 全部"),
    S(r[r.gap <= -0.01].ex_t0, "烂板 低开<=-1%"),
    S(r[r.gap <= -0.03].ex_t0, "烂板 低开<=-3%"),
    S(h.ex_t0, "硬板 全部"),
    S(h[h.gap <= -0.01].ex_t0, "硬板 低开<=-1%"),
])
print(neutral.to_string(index=False))

print("\n=== C. 分半年稳定性 ===")
for lab in ["H1(2025.11-2026.05)", "H2(2026.06-2026.12)"]:
    g = r[r.half == lab]
    print(f"{lab}: n={len(g)} 烂板全部 {S(g.t0,'')['均值']}% 低开<=-1% {S(g[g.gap<=-0.01].t0,'')['均值']}% "
          f"低开<=-3% {S(g[g.gap<=-0.03].t0,'')['均值']}% | 硬板全部 {S(h[h.half==lab].t0,'')['均值']}%")

print("\n=== D. 可成交性：低开烂板是否可能买不到 ===")
lo = r[r.gap <= -0.01].copy()
lo["amt_day"] = lo.a935 / lo.amt_share
print("样本", len(lo))
print("开盘价即涨停(买不到) 比例: %.2f%%" % ((lo.o935 >= lo.prev_close * 1.095).mean() * 100))
print("首5min成交额 中位 %.2f亿 | 全天 %.2f亿" % (lo.a935.median() / 1e8, lo.amt_day.median() / 1e8))
print("首5min成交额<3000万 的比例: %.1f%%" % ((lo.a935 < 3e7).mean() * 100))
print("全天成交额<1亿 的比例: %.1f%%" % ((lo.amt_day < 1e8).mean() * 100))

print("\n=== E. 定义敏感性（不同烂板口径，低开<=-1% 开盘买->今收）===")
defs = {
    "主定义 opens>=3|(>=2&薄封单)|首封>=14:30": r,
    "宽 opens>=2 或 首封>=14:00": df[(df.opens >= 2) | (df.first_seal >= "14:00")],
    "窄 opens>=5": df[df.opens >= 5],
    "只看开板次数>=3": df[df.opens >= 3],
    "只看尾盘板 首封>=14:30": df[df.first_seal >= "14:30"],
    "只看薄封单 seal_ratio<0.5%": df[df.seal_ratio < 0.005],
}
for k, g in defs.items():
    g = g[g.gap.notna() & (g.nbar >= 40)]
    sub = g[g.gap <= -0.01]
    st = S(sub.t0, "")
    print(f"  {k:<44} n={st['n']:>4} 均值 {st['均值']:>5}% 中位 {st['中位']:>5}% 胜率 {st['胜率']:>4}%")

print("\n=== F. 买入时点：9:35 / 10:00 确认后 ===")
lo = r[r.gap <= -0.01].copy()
lo["t10"] = lo.c1500 / lo.c1000 - 1
print(pd.DataFrame([
    S(lo.t0, "开盘价买"),
    S(lo.t935, "9:35买"),
    S(lo.t10, "10:00买"),
    S(lo[(lo.c935 / lo.prev_close - 1) > 0].t935, "9:35收复昨收后买"),
    S(lo[(lo.c1000 / lo.prev_close - 1) > 0].t10, "10:00收复昨收后买"),
]).to_string(index=False))
