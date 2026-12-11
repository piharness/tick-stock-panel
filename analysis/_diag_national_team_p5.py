"""证伪检验 4：2015 的「看得见谁买了什么」是否成立。

用户断言：2015 年买个股 → 龙虎榜上直接出现，看得见「谁买了什么」。

检验：
  I1. 本地龙虎榜覆盖起止 → 2015 是否可验证
  I2. 2015-07-06（证金入市首个交易日）大市值超额 +6.97pp，是否集中在少数行业
      （若集中在银行/保险/石油 ⇒ 可定位，过程可见；
        若均匀分布 ⇒ 只是 beta，过程不可归因）
  I3. 同口径看 2026 年最极端的单日，行业集中度对比
"""
from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STK = str(DATA / "kline_daily_enriched" / "date=*" / "part.parquet")
INST = str(DATA / "instruments" / "*.parquet")
HY = str(DATA / "ext_data" / "ext_hy_ths" / "part.parquet")
DT = str(DATA / "dragon_tiger" / "date=*" / "part.parquet")


def i1_dragon_tiger_coverage() -> None:
    print("=" * 96)
    print("I1. 龙虎榜本地覆盖")
    print("=" * 96)
    con = duckdb.connect()
    try:
        df = con.execute(f"select min(date) d0, max(date) d1, count(*) n, count(distinct date) nd from read_parquet('{DT}')").df()
        print(df.to_string(index=False))
    except Exception as e:
        print("  读取失败：", e)
    con.close()


def industry_snapshot(day: str, label: str, topn: int = 12) -> pd.DataFrame:
    con = duckdb.connect(config={"threads": 8})
    q = f"""
    with inst as (select symbol, total_shares from read_parquet('{INST}')),
    hy as (select symbol, "所属同花顺行业" as ind from read_parquet('{HY}')),
    d as (
      select k.symbol, k.change_pct, k.amount, k.close * i.total_shares as mktcap, hy.ind
      from read_parquet('{STK}') k
      left join inst i on i.symbol = k.symbol
      left join hy on hy.symbol = k.symbol
      where k.date = DATE '{day}' and k.amount > 0
    )
    select ind, count(*) n, median(change_pct) med_ret, sum(amount) amt,
           median(mktcap) med_cap
    from d where ind is not null group by 1 having count(*) >= 8
    order by med_ret desc
    """
    df = con.execute(q).df()
    con.close()
    if df.empty:
        print(f"  [{label}] {day} 无数据")
        return df

    mkt = con_all = None
    # 全市场中位
    con = duckdb.connect()
    mkt = con.execute(
        f"select median(change_pct) m from read_parquet('{STK}') where date = DATE '{day}' and amount>0"
    ).fetchone()[0]
    con.close()

    df["ex_mkt_pp"] = (df.med_ret - mkt) * 100
    print(f"\n  [{label}] {day}  全市场中位={mkt*100:+.2f}%  行业数={len(df)}")
    print(f"  行业超额收益 Top{topn}（pp，相对全市场中位）：")
    print(df.head(topn)[["ind", "n", "med_ret", "ex_mkt_pp", "amt"]].to_string(index=False))
    print(f"  最弱 {topn}：")
    print(df.tail(6)[["ind", "n", "med_ret", "ex_mkt_pp"]].to_string(index=False))
    return df


def concentration_stats(df: pd.DataFrame, label: str) -> None:
    """行业超额的横截面离散度：越小越像 beta，越大越像定向买盘。"""
    if df.empty:
        return
    ex = df["ex_mkt_pp"]
    print(f"  [{label}] 行业超额：std={ex.std():.2f}pp  IQR={ex.quantile(.75)-ex.quantile(.25):.2f}pp  "
          f"最大={ex.max():+.2f}pp  最小={ex.min():+.2f}pp")


def main() -> None:
    pd.set_option("display.width", 200)
    i1_dragon_tiger_coverage()

    print("\n" + "=" * 96)
    print("I2. 2015-07-06（证金入市首日）行业分解")
    print("=" * 96)
    d1 = industry_snapshot("2015-07-06", "2015 证金入市首日")
    concentration_stats(d1, "2015-07-06")

    print("\n" + "=" * 96)
    print("I2b. 对照：2015-07-03（入市前一交易日）")
    print("=" * 96)
    d0 = industry_snapshot("2015-07-03", "2015 入市前")
    concentration_stats(d0, "2015-07-03")

    print("\n" + "=" * 96)
    print("I3. 2026 最极端单日行业分解")
    print("=" * 96)
    for day, lab in [("2026-03-23", "2026 最极端跌日"), ("2026-11-20", "2026-11-20 跌"), ("2026-07-20", "2026-07-20 large_ex_small 极值")]:
        d = industry_snapshot(day, lab)
        concentration_stats(d, lab)


if __name__ == "__main__":
    main()
