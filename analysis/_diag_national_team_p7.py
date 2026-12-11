"""交叉验证：公开信息里的「国家队行为」在本地盘面上是否可见。

对照四件事：
  V1. 2026 上下半年风格切换（公开：上证50 H2 -5.2% vs 中证1000 H2 -30.4%）
  V2. 10-11 月 ETF 承接（公开：股票型ETF净流入 8479 亿，跌日正向申购）
  V3. 11-27 国常会当日的盘面反应（公开：上证 +3.73%、创业板 +11.61%、成交 2 万亿）
  V4. 12 月是否延续（公开：11-26 见底 3877.82）
"""
from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STK = str(DATA / "kline_daily_enriched" / "date=*" / "part.parquet")
IDX = str(DATA / "kline_index_daily" / "date=*" / "part.parquet")
ETF = str(DATA / "kline_etf_daily" / "date=*" / "part.parquet")
INST = str(DATA / "instruments" / "*.parquet")

BROAD6 = ["510300.SH", "510050.SH", "510500.SH", "159915.SZ", "588000.SH", "512100.SH"]


def v1_style() -> None:
    con = duckdb.connect(config={"threads": 8})
    q = f"""
    select symbol, date, close from read_parquet('{IDX}')
    where symbol in ('000016.SH','000300.SH','000905.SH','000852.SH','399006.SZ','000688.SH','000001.SH')
    order by symbol, date
    """
    df = con.execute(q).df()
    con.close()
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values(["symbol", "date"])
    df["ret"] = df.groupby("symbol")["close"].pct_change()

    df["half"] = np.where(df.date < pd.Timestamp("2026-07-01"), "H1", "H2")
    df = df[df.date >= pd.Timestamp("2026-01-01")]

    g = df.groupby(["symbol", "half"]).apply(
        lambda x: (1 + x.ret.fillna(0)).prod() - 1, include_groups=False
    ).unstack()
    g.columns = [f"{c}_%" for c in g.columns]
    g = (g * 100).round(1)

    names = {"000016.SH": "上证50", "000300.SH": "沪深300", "000905.SH": "中证500",
             "000852.SH": "中证1000", "399006.SZ": "创业板指", "000688.SH": "科创50",
             "000001.SH": "上证指数"}
    g.index = [names.get(i, i) for i in g.index]
    print("=" * 76)
    print("V1. 2026 上下半年风格（本地指数日线，%）")
    print("=" * 76)
    print(g.to_string())
    if "H1_%" in g.columns and "H2_%" in g.columns:
        print(f"\n  H1 小盘−大盘 = {g.loc['中证1000','H1_%'] - g.loc['上证50','H1_%']:+.1f}pp")
        print(f"  H2 小盘−大盘 = {g.loc['中证1000','H2_%'] - g.loc['上证50','H2_%']:+.1f}pp")


def v2_v3_v4() -> None:
    con = duckdb.connect(config={"threads": 8})
    ph = ",".join(f"'{s}'" for s in BROAD6)
    etf = con.execute(f"""
        select symbol, date, amount, close from read_parquet('{ETF}')
        where symbol in ({ph}) order by date
    """).df()
    mkt = con.execute(f"""
        select date, sum(amount) mkt_amt, median(change_pct) med_ret, count(*) n
        from read_parquet('{STK}') where date >= DATE '2026-09-01'
        group by 1 order by 1
    """).df()
    idx = con.execute(f"""
        select date, close, amount from read_parquet('{IDX}') where symbol='000300.SH' order by date
    """).df()
    con.close()

    for d in (etf, mkt, idx):
        d["date"] = pd.to_datetime(d["date"])

    daily = etf.groupby("date", as_index=False).amount.sum().rename(columns={"amount": "etf_amt"})
    daily = daily.merge(mkt, on="date", how="inner").merge(idx, on="date", how="left")
    daily = daily.sort_values("date").reset_index(drop=True)
    daily["etf_share"] = daily.etf_amt / daily.mkt_amt * 100
    daily["share_ma20"] = daily.etf_share.shift(1).rolling(20, min_periods=10).mean()
    daily["share_ratio"] = daily.etf_share / daily.share_ma20
    daily["hs_ret"] = daily.close.pct_change()
    daily["etf_amt_yi"] = daily.etf_amt / 1e8
    daily["mkt_amt_yi"] = daily.mkt_amt / 1e8

    print("\n" + "=" * 76)
    print("V2. 2026-10 起：跌日 ETF 承接（本地宽基6只成交额 / 全市场）")
    print("=" * 76)
    recent = daily[daily.date >= pd.Timestamp("2026-10-01")].copy()
    down = recent[recent.med_ret < -0.005]
    up = recent[recent.med_ret > 0.005]
    print(f"  10 月以来 {len(recent)} 个交易日：跌日 {len(down)} / 涨日 {len(up)}")
    print(f"  跌日 ETF 占比量比 中位={down.share_ratio.median():.3f}  均值={down.share_ratio.mean():.3f}")
    print(f"  涨日 ETF 占比量比 中位={up.share_ratio.median():.3f}  均值={up.share_ratio.mean():.3f}")
    print(f"  跌日 ETF 成交额中位 {down.etf_amt_yi.median():.0f} 亿  涨日 {up.etf_amt_yi.median():.0f} 亿")

    print("\n" + "=" * 76)
    print("V3/V4. 11-26 低点 → 11-27 国常会 → 12 月")
    print("=" * 76)
    win = daily[(daily.date >= "2026-11-17") & (daily.date <= "2026-12-11")]
    show = win[["date", "hs_ret", "med_ret", "n", "etf_amt_yi", "mkt_amt_yi", "etf_share", "share_ratio"]].copy()
    show["hs_ret"] = (show.hs_ret * 100).round(2)
    show["med_ret"] = (show.med_ret * 100).round(2)
    show["etf_share"] = show.etf_share.round(2)
    show["share_ratio"] = show.share_ratio.round(2)
    print(show.to_string(index=False))

    print("\n" + "=" * 76)
    print("V4b. 全市场成交额：10 月以来 vs 全年")
    print("=" * 76)
    allm = con2 = duckdb.connect()
    q = f"""select date, sum(amount)/1e8 amt_yi from read_parquet('{STK}')
            where date >= DATE '2026-01-01' group by 1 order by 1"""
    a = allm.execute(q).df()
    con2.close()
    a["date"] = pd.to_datetime(a["date"])
    print(f"  2026 全年日均 {a.amt_yi.mean():.0f} 亿")
    print(f"  10 月以来日均 {a[a.date>=pd.Timestamp('2026-10-01')].amt_yi.mean():.0f} 亿")
    print(f"  11 月以来日均 {a[a.date>=pd.Timestamp('2026-11-01')].amt_yi.mean():.0f} 亿")
    print(f"  11-27 当日 {a[a.date==pd.Timestamp('2026-11-27')].amt_yi.values}")


if __name__ == "__main__":
    pd.set_option("display.width", 200)
    v1_style()
    v2_v3_v4()
