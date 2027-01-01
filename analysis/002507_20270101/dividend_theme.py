"""红利主题（2027H1 判断用）：2026 表现、资金流、估值分位、拥挤度。

口径说明：
  - 000922 中证红利：CSIndex 官方日线（截至 2026-12-11）+ tick 库 12-31 收盘补齐；
    tick 库的 000922 只有稀疏样本，不能用来算月度收益。
  - 000300 / 399006 等：tick kline_index_daily（2025-10 ~ 2026-12-31 完整）。
  - ETF 份额：月末最后一日快照（不是整月求和），剔除港股/香港红利。
"""
from __future__ import annotations

import glob
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(r"D:\DSH\tick-stock-panel")
DATA = ROOT / "data"
IDX = ["000922.SH", "000300.SH", "000932.SH", "399006.SZ", "000905.SH", "000852.SH"]


def load_index():
    fs = sorted(glob.glob(str(DATA / "kline_index_daily" / "date=2025-1*" / "part.parquet"))) + \
         sorted(glob.glob(str(DATA / "kline_index_daily" / "date=2026-*" / "part.parquet")))
    lf = pl.scan_parquet(fs, extra_columns="ignore", cast_options=pl.ScanCastOptions(integer_cast="allow-float"))
    return lf.filter(pl.col("symbol").is_in(IDX)).collect().sort(["symbol", "date"])


def main():
    d = load_index()
    cs = pl.read_parquet(DATA / ".scratch" / "divyield" / "000922_csindex_pr.parquet")
    cs = cs.rename({"日期": "date", "收盘": "px", "滚动市盈率": "pe"})
    cs = cs.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10).str.to_date("%Y-%m-%d")).sort("date")
    tr = pd.read_parquet(DATA / ".scratch" / "divyield" / "H00922_csindex_tr.parquet")
    tr["日期"] = pd.to_datetime(tr["日期"])

    print("==== 2026 年价格指数收益 ====")
    for s in IDX:
        if s == "000922.SH":
            base = float(cs.filter(pl.col("date") < pl.date(2026, 1, 1))["px"][-1])
            end = float(d.filter(pl.col("symbol") == s)["close"][-1])
        else:
            x = d.filter(pl.col("symbol") == s)
            base = float(x.filter(pl.col("date") < pl.date(2026, 1, 1))["close"][-1])
            end = float(x["close"][-1])
        print(f"  {s}: {end/base-1:+.1%}")

    print("\n==== 中证红利月度收益（%） ====")
    m = cs.with_columns(pl.col("date").dt.strftime("%Y-%m").alias("ym")).group_by("ym").agg(pl.col("px").last()).sort("ym")
    px = m["px"].to_list()
    ym = m["ym"].to_list()
    for i in range(1, len(px)):
        print(f"  {ym[i]}: {px[i]/px[i-1]-1:+.1%}")
    # 12-11 → 12-31 用 tick
    tail = float(d.filter((pl.col("symbol") == "000922.SH") & (pl.col("date") == pl.date(2026, 12, 31)))["close"][0])
    print(f"  12-11 → 12-31: {tail/px[-1]-1:+.1%}")

    print("\n==== 相对强弱 中证红利/沪深300 ====")
    a = cs.select(["date", pl.col("px").alias("red")])
    b = d.filter(pl.col("symbol") == "000300.SH").select(["date", "close"]).rename({"close": "hs"})
    r = a.join(b, on="date", how="inner").sort("date").with_columns((pl.col("red") / pl.col("hs")).alias("ratio"))
    for lab, dt in [("2025-12-31", pl.date(2025, 12, 31)), ("2026-06-30", pl.date(2026, 6, 30))]:
        print(f"  {lab}: {r.filter(pl.col('date') <= dt)['ratio'][-1]:.4f}")
    print(f"  now: {r['ratio'][-1]:.4f}")
    q = r["ratio"].to_numpy()[-750:]
    for qq in (0.2, 0.5, 0.8, 0.9, 0.95):
        print(f"  3年 p{int(qq*100)}: {np.quantile(q, qq):.4f}")

    print("\n==== 估值（中证红利） ====")
    pe = cs["pe"].drop_nulls()
    for lo in (2011, 2016, 2021):
        x = cs.filter(pl.col("date") >= pl.date(lo, 1, 1))["pe"].drop_nulls()
        print(f"  PE {x[-1]:.2f} | {lo}年以来分位 {(x < x[-1]).mean():.1%} 中位 {x.median():.2f}")
    y = pl.read_parquet(DATA / ".scratch" / "divyield" / "yield_level.parquet").sort("date")
    yv = y["y_lvl"].to_numpy()
    for n, lab in [(1250, "5年"), (2500, "10年")]:
        x = yv[-n:]
        print(f"  股息率 {yv[-1]:.2f}% | {lab}分位 {(x < yv[-1]).mean():.1%} 区间 {x.min():.2f}-{x.max():.2f}")
    print(f"  vs 10Y 1.50%（2026-12-15）→ 利差 {yv[-1]-1.50:.2f}pp")

    print("\n==== 红利 ETF 份额（月末快照，剔除港股/香港） ====")
    sh = pl.read_parquet(DATA / "etf_shares" / "etf_shares.parquet").with_columns(pl.col("date").cast(pl.Date))
    sh = sh.with_columns(pl.col("date").dt.strftime("%Y-%m").alias("ym"))
    lastday = sh.group_by("ym").agg(pl.col("date").max().alias("d"))
    sh2 = sh.join(lastday, left_on=["ym", "date"], right_on=["ym", "d"], how="semi")
    red = sh2.filter(pl.col("name").str.contains("红利") & ~pl.col("name").str.contains("港股|香港|恒生"))
    agg = red.group_by("ym").agg((pl.col("shares").sum() / 1e8).round(0).alias("红利ETF份额_亿份"),
                                 pl.col("symbol").n_unique().alias("只数")).sort("ym")
    print(agg.to_pandas().to_string(index=False))

    hs = sh2.filter(pl.col("name").str.contains("300"))
    print("\n沪深300 ETF 份额（月末）：")
    print(hs.group_by("ym").agg((pl.col("shares").sum() / 1e8).round(0).alias("300ETF份额_亿份")).sort("ym").to_pandas().to_string(index=False))


if __name__ == "__main__":
    main()
