"""证伪检验 3：不可能三角 + 会计判据可测性。

用户论断：
  「托底 / 不过快上涨 / 不缩量」三者互斥，冲突时最先放弃的是「不缩量」。
  推论：慢牛 + 高成交在机制上只能靠 ETF 做市实现。

可证伪点：
  U1. 历史上是否存在「低波动 + 高换手」并存的月份？若大量存在，三角不成立。
  U2. 「缩量」是否是政策失效的证据？看缩量期之后指数的表现。
  U3. 慢牛会计判据（分红+回购 > 融资）本地可测性。

换手率口径：月成交额 / 月均总市值。用 close × total_shares 近似（当前股本，
有幸存者偏差，但用于横截面汇总的时序足够）。
波动口径：月内日度「全市场中位收益」的标准差 —— 衡量的是「指数掩盖下的个股波动」，
      比指数波动更贴近「分歧」。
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


def monthly_panel() -> pd.DataFrame:
    con = duckdb.connect(config={"threads": 8})
    q = f"""
    with inst as (select symbol, total_shares from read_parquet('{INST}')),
    d as (
      select k.date, k.symbol, k.close, k.change_pct, k.amount, k.total_shares
      from (
        select k.*, i.total_shares
        from read_parquet('{STK}') k
        left join inst i on i.symbol = k.symbol
      ) k
      where k.amount > 0
    )
    select date, count(*) n, median(change_pct) med_ret,
           sum(amount) amt,
           sum(close * total_shares) mktcap,
           sum(case when change_pct>0 then 1 else 0 end)*1.0/count(*) up_ratio
    from d group by 1 order by 1
    """
    df = con.execute(q).df()
    con.close()
    df["date"] = pd.to_datetime(df["date"])
    df["ym"] = df["date"].dt.to_period("M")

    g = df.groupby("ym")
    out = pd.DataFrame({
        "days": g.date.count(),
        "vol_daily": g.med_ret.std(),          # 月内个股中位收益的日波动
        "med_ret_m": g.med_ret.sum(),           # 月度中位累计收益（近似）
        "amt_sum": g.amt.sum(),
        "mktcap_mean": g.mktcap.mean(),
        "up_ratio": g.up_ratio.mean(),
    }).reset_index()
    out["turnover"] = out.amt_sum / out.mktcap_mean   # 月换手率
    out = out[out.days >= 10].reset_index(drop=True)
    return out


def u1_u2(mp: pd.DataFrame) -> None:
    print("=" * 100)
    print("U1/U2. 低波动 + 高换手 是否共存（2005-2026，月度）")
    print("=" * 100)
    d = mp.dropna(subset=["vol_daily", "turnover"]).copy()
    print(f"样本：{len(d)} 个月  {d.ym.min()} ~ {d.ym.max()}")
    print(f"月换手率分位: 10%={d.turnover.quantile(.1):.2f}  50%={d.turnover.quantile(.5):.2f}  "
          f"90%={d.turnover.quantile(.9):.2f}")

    # 双变量分箱
    d["vol_q"] = pd.qcut(d.vol_daily, 3, labels=["低波动", "中波动", "高波动"])
    d["to_q"] = pd.qcut(d.turnover, 3, labels=["低换手", "中换手", "高换手"])
    ct = pd.crosstab(d.vol_q, d.to_q)
    print("\n  波动 × 换手 交叉表（月份数）：")
    print(ct.to_string())

    # 关键格：低波动 + 高换手
    key = d[(d.vol_q == "低波动") & (d.to_q == "高换手")]
    exp = len(d) / 9
    print(f"\n  【关键格】低波动 + 高换手 = {len(key)} 个月（独立假设下期望 {exp:.1f}）")
    print(f"  这些月份的月度中位收益：均值 {key.med_ret_m.mean()*100:+.2f}%  "
          f"中位 {key.med_ret_m.median()*100:+.2f}%  正收益比例 {(key.med_ret_m>0).mean()*100:.0f}%")
    print(f"  最近 12 个：")
    print(key[["ym", "vol_daily", "turnover", "med_ret_m", "up_ratio"]].tail(12).to_string(index=False))

    # U2：缩量之后
    print("\n" + "=" * 100)
    print("U2. 缩量是否预示失效？—— 换手率环比下降后的次月表现")
    print("=" * 100)
    d["to_chg"] = d.turnover.pct_change()
    d["fwd1_m"] = d.med_ret_m.shift(-1)
    d["fwd3_m"] = d.med_ret_m.shift(-1).rolling(3).sum().shift(-2)
    thin = d[d.to_chg < -0.2]
    fat = d[d.to_chg > 0.2]
    print(f"  缩量(环比<-20%) n={len(thin)}  次月中位收益={thin.fwd1_m.median()*100:+.2f}%  "
          f"次月正收益比例={(thin.fwd1_m>0).mean()*100:.0f}%")
    print(f"  放量(环比>+20%) n={len(fat)}  次月中位收益={fat.fwd1_m.median()*100:+.2f}%  "
          f"次月正收益比例={(fat.fwd1_m>0).mean()*100:.0f}%")
    print(f"  全样本          n={len(d.dropna(subset=['fwd1_m']))}  次月中位收益={d.fwd1_m.median()*100:+.2f}%")

    # 分 regime
    print("\n  按时代拆开（缩量后次月）：")
    for lo, hi, lab in [("2005", "2014", "2005-2014"), ("2015", "2023", "2015-2023"), ("2024", "2026", "2024-2026")]:
        s = thin[(thin.ym.astype(str) >= lo) & (thin.ym.astype(str) <= hi + "-99")]
        if len(s):
            print(f"    {lab}: n={len(s):3d}  次月中位={s.fwd1_m.median()*100:+.2f}%  "
                  f"正收益={(s.fwd1_m>0).mean()*100:.0f}%")


def u3_accounting() -> None:
    print("\n" + "=" * 100)
    print("U3. 慢牛会计判据：本地可测性")
    print("=" * 100)
    con = duckdb.connect(config={"threads": 8})
    q = """
    select period_end, count(*) n,
           sum(pay_dividends_profits_interest_cash)/1e8 as div_int_yi,
           sum(net_financing_cash_flow)/1e8 as net_fin_yi,
           sum(net_operating_cash_flow)/1e8 as ocf_yi
    from read_parquet('data/financials/cash_flow/part.parquet')
    where period_end like '%-12-31'
    group by 1 order by 1
    """
    df = con.execute(q).df()
    print(df.to_string(index=False))
    print("\n  注：pay_dividends_profits_interest_cash 含利息支出，高估分红；")
    print("      net_financing_cash_flow 含借款/还款，不只是股权融资。")
    print("      年报口径才有全年意义；本地仅 2024 起完整。")

    # 净利润对照
    q2 = """
    select period_end, sum(net_income_attributable)/1e8 as ni_yi
    from read_parquet('data/financials/income/part.parquet')
    where period_end like '%-12-31' group by 1 order by 1
    """
    ni = con.execute(q2).df()
    print("\n  归母净利润（年报，亿元）：")
    print(ni.to_string(index=False))
    con.close()


def main() -> None:
    pd.set_option("display.width", 220)
    mp = monthly_panel()
    outdir = DATA / "research" / "national_team"
    outdir.mkdir(parents=True, exist_ok=True)
    mp.to_parquet(outdir / "monthly_panel.parquet", index=False)
    u1_u2(mp)
    u3_accounting()


if __name__ == "__main__":
    main()
