"""证伪检验 5：ETF 成交额占比上升，是国家队还是市场结构迁移？

用户隐含假设：ETF 成交额/份额变化主要反映国家队行为。
替代解释：整个市场的交易在从个股迁移到 ETF（费率、T+0、被动化），
          与国家队无关。

判据：
  E1. ETF 成交额占全市场比重的趋势 —— 若主要由宽基驱动，偏向国家队；
      若行业/主题同步甚至更快，偏向市场结构迁移。
  E2. 缩量期小市值流动性是否真的被抽干（用户操作含义第 3 条）。
  E3. 指数掩盖程度：沪深300 收益 vs 全市场中位收益，在缩量期是否扩大。
"""
from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
ETF = str(DATA / "kline_etf_daily" / "date=*" / "part.parquet")
INST_ETF = str(DATA / "instruments_etf" / "*.parquet")
STK = str(DATA / "kline_daily_enriched" / "date=*" / "part.parquet")
IDX = str(DATA / "kline_index_daily" / "date=*" / "part.parquet")
INST = str(DATA / "instruments" / "*.parquet")

BROAD_KEYS = ["沪深300", "上证50", "中证500", "中证1000", "中证2000", "创业板", "科创50",
              "科创100", "A500", "中证A50", "上证180", "深证100", "双创", "中证800",
              "中证100", "MSCI", "国证2000", "上证综指", "深证成指", "中证全指", "科创综指"]
BOND_KEYS = ["债", "短融", "货币", "日利", "添益", "国开", "政金", "融资", "现金"]


def classify(name: str) -> str:
    if not isinstance(name, str):
        return "other"
    if any(k in name for k in BOND_KEYS):
        return "bond"
    if any(k in name for k in BROAD_KEYS):
        return "broad"
    return "industry"


def main() -> None:
    pd.set_option("display.width", 220)
    con = duckdb.connect(config={"threads": 8})

    # --- E1 ---
    etf = con.execute(f"""
        select e.symbol, e.date, e.amount, i.name
        from read_parquet('{ETF}') e
        left join read_parquet('{INST_ETF}') i on i.symbol = e.symbol
        where e.amount > 0
    """).df()
    etf["cls"] = etf["name"].apply(classify)

    print("=" * 96)
    print("E1. ETF 分类成交额（亿元/日，均值）")
    print("=" * 96)
    cnt = etf.groupby("cls").symbol.nunique()
    print("  只数：", cnt.to_dict())

    etf["ym"] = pd.to_datetime(etf["date"]).dt.to_period("M")
    # 用日均而非月总和，避免不完整月份（如 12 月只有 8 个交易日）失真
    piv = (etf.pivot_table(index="ym", columns="cls", values="amount", aggfunc="sum")
           / etf.groupby("ym").date.nunique().values[:, None] / 1e8)
    piv = piv[[c for c in ["broad", "industry", "bond", "other"] if c in piv.columns]]
    print("\n  月度成交额（亿元）：")
    print(piv.round(0).to_string())

    print("\n  首月 vs 末月 变化：")
    for c in piv.columns:
        a, b = piv[c].iloc[0], piv[c].iloc[-1]
        print(f"    {c:9s} {a:8.0f} → {b:8.0f}  ({b/a:.2f}×)")

    # 股票类内部结构
    if "broad" in piv.columns and "industry" in piv.columns:
        stock = piv[["broad", "industry"]].copy()
        stock["ind_share_%"] = stock["industry"] / stock.sum(axis=1) * 100
        print("\n  股票型内部：行业/主题占比（%）")
        print(stock["ind_share_%"].round(1).to_string())

    # --- E2/E3 ---
    print("\n" + "=" * 96)
    print("E2/E3. 缩量期的小市值流动性与指数掩盖")
    print("=" * 96)
    d = con.execute(f"""
        with inst as (select symbol, total_shares from read_parquet('{INST}')),
        k as (
          select x.date, x.symbol, x.change_pct, x.amount, x.close * i.total_shares as mktcap
          from read_parquet('{STK}') x
          left join inst i on i.symbol = x.symbol
          where x.amount > 0
        )
        select date, symbol, change_pct, amount, mktcap from k
    """).df()
    con.close()

    d["rk"] = d.groupby("date")["mktcap"].rank(pct=True)
    d["grp"] = pd.cut(d["rk"], [0, 0.5, 1.0], labels=["small", "large"])
    daily = d.groupby(["date", "grp"], observed=True).agg(
        amt=("amount", "sum"), med=("change_pct", "median")
    ).unstack("grp")
    daily.columns = [f"{a}_{b}" for a, b in daily.columns]
    daily = daily.reset_index()
    daily["small_amt_share"] = daily.amt_small / (daily.amt_small + daily.amt_large) * 100
    daily["amt_total"] = daily.amt_small + daily.amt_large
    daily["amt_ratio"] = daily.amt_total / daily.amt_total.shift(1).rolling(20, min_periods=15).mean()
    daily["spread"] = daily.med_large - daily.med_small

    idx = pd.read_parquet(DATA / "research" / "national_team" / "metrics_2026.parquet")
    idx["date"] = pd.to_datetime(idx["date"])
    daily = daily.merge(idx[["date", "med_ret"]], on="date", how="inner")

    hs = duckdb.connect().execute(f"""
        select date, close from read_parquet('{IDX}') where symbol='000300.SH' order by date
    """).df()
    hs["date"] = pd.to_datetime(hs["date"])
    hs["hs300_ret"] = hs.close.pct_change()
    daily = daily.merge(hs[["date", "hs300_ret"]], on="date", how="left")
    daily["idx_gap"] = daily.hs300_ret - daily.med_ret   # >0 表示指数强于中位个股

    dd = daily.dropna(subset=["amt_ratio"]).copy()
    thin = dd[dd.amt_ratio < 0.85]
    fat = dd[dd.amt_ratio > 1.15]
    mid = dd[(dd.amt_ratio >= 0.95) & (dd.amt_ratio <= 1.05)]

    print(f"  样本 {len(dd)} 天")
    for lab, s in [("缩量(<0.85)", thin), ("常态(0.95~1.05)", mid), ("放量(>1.15)", fat)]:
        print(f"    {lab:18s} n={len(s):3d}  小盘成交额占比={s.small_amt_share.mean():.2f}%  "
              f"大-小中位差={s.spread.mean()*100:+.3f}pp  指数掩盖={s.idx_gap.mean()*100:+.3f}pp")

    # 集中度趋势
    x = np.arange(len(dd))
    sl = np.polyfit(x, dd.small_amt_share.values, 1)[0] * 250
    print(f"\n  小盘成交额占比年化漂移 = {sl:+.2f} pp/年（负 = 流动性向大盘集中）")
    print(f"  首月均值={dd.small_amt_share.head(20).mean():.2f}%  末月均值={dd.small_amt_share.tail(20).mean():.2f}%")

    outdir = DATA / "research" / "national_team"
    daily.to_parquet(outdir / "liquidity_daily.parquet", index=False)


if __name__ == "__main__":
    main()
