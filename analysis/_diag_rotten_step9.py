# -*- coding: utf-8 -*-
"""第九步（重写）：A 股 T+1 —— 开盘买入当日不可卖，持有到 T+2 的真实收益"""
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
con.execute(f"""
CREATE OR REPLACE TABLE m5 AS
SELECT symbol, date::DATE AS d, count(*) AS nbar,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN open  END) AS o935,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN close END) AS c935,
  max(CASE WHEN strftime(datetime,'%H:%M')='09:35' THEN amount END) AS a935,
  max(CASE WHEN strftime(datetime,'%H:%M')='15:00' THEN close END) AS c1500,
  sum(amount) AS amt_day
FROM read_parquet({files!r}) GROUP BY 1,2
""")
con.execute("CREATE OR REPLACE TABLE cal AS SELECT DISTINCT d FROM m5 ORDER BY d")
con.execute("CREATE OR REPLACE TABLE calx AS SELECT d, lead(d) OVER (ORDER BY d) AS d1, lead(d,2) OVER (ORDER BY d) AS d2 FROM cal")
con.execute("""
CREATE OR REPLACE TABLE fwd AS
SELECT m.symbol, m.d,
  lead(m.o935)  OVER (PARTITION BY m.symbol ORDER BY m.d) AS o1,
  lead(m.c1500) OVER (PARTITION BY m.symbol ORDER BY m.d) AS c1,
  lead(m.c935)  OVER (PARTITION BY m.symbol ORDER BY m.d) AS c935_1,
  lead(m.d)     OVER (PARTITION BY m.symbol ORDER BY m.d) AS d_lead,
  lead(m.o935,2)  OVER (PARTITION BY m.symbol ORDER BY m.d) AS o2,
  lead(m.c1500,2) OVER (PARTITION BY m.symbol ORDER BY m.d) AS c2,
  lead(m.c935,2)  OVER (PARTITION BY m.symbol ORDER BY m.d) AS c935_2,
  lead(m.d,2)     OVER (PARTITION BY m.symbol ORDER BY m.d) AS d_lead2
FROM m5 m
""")

r = pd.read_parquet(".pytest_tmp/rotten/final.parquet")
r["d"] = pd.to_datetime(r["d"])
r = r[r.is_rotten & r.gap.notna() & (r.nbar >= 40)].copy()
print("烂板样本", len(r))

cx = con.execute("SELECT * FROM calx").df()
cx["d"] = pd.to_datetime(cx.d)
cx["d1"] = pd.to_datetime(cx.d1)
cx["d2"] = pd.to_datetime(cx.d2)
r = r.merge(cx, on="d", how="left")

fw = con.execute("SELECT * FROM fwd").df()
for c in ["d", "d_lead", "d_lead2"]:
    fw[c] = pd.to_datetime(fw[c])
r = r.merge(fw[["symbol", "d", "o1", "c1", "c935_1", "d_lead", "o2", "c2", "c935_2", "d_lead2"]],
            on=["symbol", "d"], how="left")

bad = (r.d_lead.notna()) & (r.d_lead != r.d1)
d2ok = (r.d_lead2.notna()) & (r.d_lead2 != r.d2)
print("次日错位(停牌/缺日) %d 条剔除, T+2 错位 %d 条剔除" % (bad.sum(), d2ok.sum()))
for c in ["o1", "c1", "c935_1"]:
    r.loc[bad, c] = np.nan
for c in ["o2", "c2", "c935_2"]:
    r.loc[d2ok, c] = np.nan

FEE = 0.0030
r["r_T0sell"] = r.c1500 / r.o935 - 1
r["r_night"] = r.o2 / r.c1500 - 1
r["r_hold_open"] = r.o2 / r.o935 - 1
r["r_hold_935"] = r.c935_2 / r.o935 - 1
r["r_hold_close"] = r.c2 / r.o935 - 1


def S(s, name, fee=FEE):
    s = (s - fee).dropna()
    if len(s) < 30:
        return None
    return dict(sig=name, n=len(s), 均值=round(s.mean() * 100, 2), 中位=round(s.median() * 100, 2),
                胜率=round((s > 0).mean() * 100, 1), 波动=round(s.std() * 100, 2),
                夏普=round(s.mean() / s.std() * np.sqrt(250), 2) if s.std() else np.nan,
                p5=round(s.quantile(0.05) * 100, 2))


print("\n=== K. T+1 制度下的真实收益（扣 0.30%）===")
rows = []
for thr in [0, -0.01, -0.02, -0.03]:
    sub = r[r.gap <= thr]
    rows.append(S(sub.r_hold_open, f"低开<={thr:.0%} T+1开->T+2开"))
    rows.append(S(sub.r_hold_935, f"低开<={thr:.0%} T+1开->T+2 9:35"))
    rows.append(S(sub.r_hold_close, f"低开<={thr:.0%} T+1开->T+2收"))
print(pd.DataFrame([x for x in rows if x]).to_string(index=False))

print("\n=== L. 收益拆解：日内 vs 隔夜 ===")
for thr in [0, -0.01, -0.03]:
    sub = r[r.gap <= thr]
    print(f"  低开<={thr:.0%}  T+0日内(违规) {(sub.r_T0sell-0.0015).mean()*100:>6.2f}% | "
          f"隔夜(收->次日开) {(sub.r_night).mean()*100:>6.2f}% | "
          f"T+2 9:35->收 {(sub.c2/sub.c935_2-1).mean()*100:>6.2f}%")


print("\n=== M. 组合回测（T+1，每日等权，扣 0.30%）===")
def portfolio(mask, name):
    s = r[mask & r.r_hold_close.notna()].copy()
    if len(s) == 0:
        print(f"  {name}: 无样本")
        return
    g = (s.groupby("d").r_hold_close.mean() - FEE)
    alld = pd.Series(sorted(r.d.dropna().unique()))
    g = g.reindex(alld).fillna(0.0)
    eq = (1 + g).cumprod()
    yrs = len(g) / 250
    print(f"  {name:<28} 建仓日{(s.groupby('d').size()>0).sum():>3} 日均{s.groupby('d').size().mean():>5.1f}只 "
          f"年化{(eq.iloc[-1]**(1/yrs)-1)*100:>8.1f}% 夏普{g.mean()/g.std()*np.sqrt(250):>5.2f} "
          f"回撤{(eq/eq.cummax()-1).min()*100:>6.1f}% 日胜率{(g>0).mean()*100:>4.1f}%")


portfolio(r.gap <= 0, "烂板 低开")
portfolio(r.gap <= -0.01, "烂板 低开<=-1%")
portfolio(r.gap <= -0.03, "烂板 低开<=-3%")
portfolio(r.is_hard & (r.gap <= -0.01), "对照 硬板低开<=-1%")

r.to_parquet(".pytest_tmp/rotten/t1.parquet", index=False)
