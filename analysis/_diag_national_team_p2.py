"""证伪检验 1：用同一套「痕迹指标」比较 2015（买个股）与 2025-26（买 ETF）。

核心问题：用户声称
  - 2015 买个股 → 龙虎榜看得见「谁买了什么」
  - 2024+ 买 ETF → 成交额看不出，只能靠份额
  → 结论「执行痕迹越来越不可观测」

可证伪点：
  T1. 「2015 看得见」在本地是否可验证？龙虎榜本地起于 2025-11，2015 无数据。
  T2. 若用**个股横截面**这套指标（两边都算得出来），2025-26 的托底痕迹是否真的更弱？
  T3. 2015 的「看得见」到底是「看见过程」还是「看见结果的极端形态」（涨跌停/停牌）？

指标（全部只用个股日线，两个时代同口径）：
  med_ret        全市场中位收益 —— 指数掩盖个股的程度
  up_ratio       上涨家数比
  large_ex_small 大市值组中位收益 − 小市值组中位收益 —— 「托大盘」的直接痕迹
  conc_top50     成交额前 50 只占全市场比重 —— 「买权重」的直接痕迹
  amt_ratio      全市场成交额 / 前20日均额 —— 放量/缩量
  limit_down_n   跌停家数（按板规则自算）—— 极端形态
"""
from __future__ import annotations

import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STK_GLOB = str(DATA / "kline_daily_enriched" / "date=*" / "part.parquet")
INST_GLOB = str(DATA / "instruments" / "*.parquet")


def limit_pct(symbol: str, name: str) -> float:
    """按板块规则给出涨跌停幅度。"""
    code = symbol.split(".")[0]
    if name and "ST" in name.upper():
        return 0.05
    if code.startswith(("300", "301", "688", "689")):
        return 0.20
    if code.startswith(("8", "4", "9")) and symbol.endswith(".BJ"):
        return 0.30
    if code.startswith(("83", "87", "43", "92")):
        return 0.30
    return 0.10


def load(start: str, end: str) -> pd.DataFrame:
    con = duckdb.connect(config={"threads": 8})
    q = f"""
    with inst as (
        select symbol, name, total_shares from read_parquet('{INST_GLOB}')
    )
    select k.symbol, k.date, k.close, k.change_pct, k.amount, k.volume,
           k.turnover_rate, i.name, i.total_shares
    from read_parquet('{STK_GLOB}') k
    left join inst i on i.symbol = k.symbol
    where k.date between DATE '{start}' AND DATE '{end}'
      and k.amount > 0
    """
    df = con.execute(q).df()
    con.close()
    return df


def add_size(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["mktcap"] = df["close"] * df["total_shares"]
    # 每日横截面市值排名分三组
    df["rk"] = df.groupby("date")["mktcap"].rank(pct=True)
    df["size_grp"] = pd.cut(df["rk"], [0, 0.3, 0.7, 1.0], labels=["small", "mid", "large"])
    return df


def daily_metrics(df: pd.DataFrame) -> pd.DataFrame:
    df = add_size(df)

    def _lim(row):
        return limit_pct(row.symbol, row.name if isinstance(row.name, str) else "")

    # 跌停判定：change_pct 是小数，需按板规则
    lim = df.apply(_lim, axis=1)
    df["is_limit_down"] = (df.change_pct <= -(lim - 0.005))
    df["is_limit_up"] = (df.change_pct >= (lim - 0.005))

    g = df.groupby("date")
    out = pd.DataFrame({
        "n": g.symbol.count(),
        "med_ret": g.change_pct.median(),
        "mean_ret": g.change_pct.mean(),
        "up_ratio": g.change_pct.apply(lambda s: (s > 0).mean()),
        "amt": g.amount.sum(),
        "limit_down_n": g.is_limit_down.sum(),
        "limit_up_n": g.is_limit_up.sum(),
    })

    # 大 vs 小
    lg = df[df.size_grp == "large"].groupby("date").change_pct.median()
    sm = df[df.size_grp == "small"].groupby("date").change_pct.median()
    out["large_med"] = lg
    out["small_med"] = sm
    out["large_ex_small"] = lg - sm

    # 成交额集中度
    top = (df.sort_values(["date", "amount"], ascending=[True, False])
             .groupby("date").head(50).groupby("date").amount.sum())
    out["conc_top50"] = top / out["amt"]

    out = out.reset_index()
    out["amt_ma20"] = out["amt"].shift(1).rolling(20, min_periods=15).mean()
    out["amt_ratio"] = out["amt"] / out["amt_ma20"]
    return out


def summarize(period: str, m: pd.DataFrame, ret_col: str = "med_ret") -> dict:
    """把一个时期分成 跌/平/涨 三组，给出各指标的均值。"""
    d = m.dropna(subset=["amt_ratio", ret_col]).copy()
    res = {"period": period, "days": len(d)}
    buckets = {
        "极端跌(<-2%)": d[ret_col] < -0.02,
        "跌(-2~-0.5%)": (d[ret_col] >= -0.02) & (d[ret_col] < -0.005),
        "平(±0.5%)": (d[ret_col] >= -0.005) & (d[ret_col] <= 0.005),
        "涨(0.5~2%)": (d[ret_col] > 0.005) & (d[ret_col] <= 0.02),
        "极端涨(>2%)": d[ret_col] > 0.02,
    }
    for k, mask in buckets.items():
        sub = d[mask]
        if len(sub) == 0:
            continue
        res[f"{k}_n"] = len(sub)
        res[f"{k}_large_ex_small"] = round(sub.large_ex_small.mean() * 100, 3)
        res[f"{k}_conc_top50"] = round(sub.conc_top50.mean() * 100, 2)
        res[f"{k}_amt_ratio"] = round(sub.amt_ratio.mean(), 3)
        res[f"{k}_up_ratio"] = round(sub.up_ratio.mean() * 100, 1)
        res[f"{k}_limit_down"] = round(sub.limit_down_n.mean(), 0)
    return res


def main() -> None:
    pd.set_option("display.width", 260)
    pd.set_option("display.max_columns", 100)

    print("=" * 100)
    print("T3：2015 的「看得见」是过程还是结果形态？")
    print("=" * 100)
    df15 = load("2015-06-01", "2015-09-30")
    m15 = daily_metrics(df15)
    win = m15[(m15.date >= "2015-06-15") & (m15.date <= "2015-07-15")]
    print(win[["date", "n", "med_ret", "up_ratio", "limit_down_n", "limit_up_n",
               "large_ex_small", "conc_top50", "amt_ratio"]].to_string(index=False))

    print("\n" + "=" * 100)
    print("T2：两个时代的痕迹强度对比（同口径）")
    print("=" * 100)
    df26 = load("2025-11-04", "2026-12-10")
    m26 = daily_metrics(df26)

    # 2026 用中位收益分组；2015 用同样的中位收益分组
    rows = [summarize("2015 股灾窗口(06-15~09-30)", m15),
            summarize("2025-11~2026-12 全样本", m26)]
    cmp = pd.DataFrame(rows).set_index("period").T
    print(cmp.to_string())

    print("\n" + "=" * 100)
    print("T2b：2026 样本的极端日（中位收益 < -1%）")
    print("=" * 100)
    ext = m26[m26.med_ret < -0.01].sort_values("med_ret")
    print(ext[["date", "n", "med_ret", "up_ratio", "limit_down_n",
               "large_ex_small", "conc_top50", "amt_ratio"]].to_string(index=False))

    print("\n" + "=" * 100)
    print("T2c：2015 极端日的 large_ex_small（买大盘痕迹）")
    print("=" * 100)
    ext15 = m15[m15.med_ret < -0.02].sort_values("med_ret")
    print(ext15[["date", "n", "med_ret", "up_ratio", "limit_down_n",
                 "large_ex_small", "conc_top50", "amt_ratio"]].to_string(index=False))

    print("\n" + "=" * 100)
    print("汇总：large_ex_small 在极端下跌日的分布")
    print("=" * 100)
    for label, m in [("2015", m15), ("2026", m26)]:
        s = m.loc[m.med_ret < -0.01, "large_ex_small"].dropna() * 100
        if len(s):
            print(f"  {label}: n={len(s)}  中位={s.median():+.3f}pp  均值={s.mean():+.3f}pp  "
                  f"正比例={100*(s>0).mean():.0f}%")

    print("\n" + "=" * 100)
    print("汇总：conc_top50 在极端下跌日 vs 全样本")
    print("=" * 100)
    for label, m in [("2015", m15), ("2026", m26)]:
        allc = m["conc_top50"].dropna() * 100
        exc = m.loc[m.med_ret < -0.01, "conc_top50"].dropna() * 100
        print(f"  {label}: 全样本均值={allc.mean():.2f}%  极端跌日均值={exc.mean():.2f}%  "
              f"差={exc.mean()-allc.mean():+.2f}pp")

    # 保存中间结果
    outdir = ROOT / "data" / "research" / "national_team"
    outdir.mkdir(parents=True, exist_ok=True)
    m15.to_parquet(outdir / "metrics_2015.parquet", index=False)
    m26.to_parquet(outdir / "metrics_2026.parquet", index=False)
    print(f"\n[saved] {outdir}")


if __name__ == "__main__":
    main()
