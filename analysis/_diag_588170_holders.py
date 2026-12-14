"""588170 常识层面的核算：份额是"谁的钱、什么成本、换手多快"。

不做生命周期判断（数据不支持），只做小学算术 + 会计口径：
  1. 增量资金成本：份额日增量 × 当日复权收盘，加权到总份额 —— 估"平均入场价"
  2. 规模与换手的错位：规模涨了多少，价格跌了多少
  3. 同赛道拆分潮的时间共识（2026-06/07 五只半导体 ETF 集中拆分）

注意：份额在拆分日会 ×ratio，必须先按 ratio 还原成"同一口径份数"，否则那天会被
读成一笔巨额申购。
"""

from __future__ import annotations

import sys
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.etf_adjust import load_adjusted, splits_of  # noqa: E402

SYMBOL = "588170.SH"


def main() -> None:
    px = (load_adjusted(ROOT / "data")
          .filter(pl.col("symbol") == SYMBOL)
          .select(["date", "close"]).sort("date"))
    sh = (pl.read_parquet(ROOT / "data" / "etf_shares" / "etf_shares.parquet")
          .filter(pl.col("symbol") == SYMBOL)
          .with_columns(pl.col("date").cast(pl.String).str.slice(0, 10))
          .select(["date", "shares"]).sort("date"))

    # 把拆分日之前的份额 ×ratio，还原成"当前口径份数"
    sp = splits_of(ROOT / "data", SYMBOL)
    for row in sp.iter_rows(named=True):
        ratio = float(row["ratio"])
        sh = sh.with_columns(
            pl.when(pl.col("date") < row["ex_date"]).then(pl.col("shares") * ratio)
            .otherwise(pl.col("shares")).alias("shares"))

    d = sh.join(px, on="date", how="inner").sort("date")
    d = d.with_columns([
        (pl.col("shares") / 1e8).alias("yi"),
        pl.col("shares").diff().alias("d_sh"),
    ]).with_columns((pl.col("d_sh") * pl.col("close") / 1e8).alias("flow_yi"))

    first, last = d.row(0, named=True), d.row(-1, named=True)
    print(f"份额数据 {first['date']} ~ {last['date']}，{d.height} 天")
    print(f"  起点 {first['yi']:.1f} 亿份 @ {first['close']:.3f} = {first['yi'] * first['close']:.0f} 亿元")
    print(f"  现在 {last['yi']:.1f} 亿份 @ {last['close']:.3f} = {last['yi'] * last['close']:.0f} 亿元")

    inflow = d.filter(pl.col("d_sh") > 0)
    outflow = d.filter(pl.col("d_sh") < 0)
    buy_sh = inflow["d_sh"].sum() / 1e8
    sell_sh = -outflow["d_sh"].sum() / 1e8
    buy_amt = inflow["flow_yi"].sum()
    sell_amt = -outflow["flow_yi"].sum()
    print(f"\n净申购 {buy_sh:.1f} 亿份（{buy_amt:.0f} 亿元） / 净赎回 {sell_sh:.1f} 亿份（{sell_amt:.0f} 亿元）")
    print(f"  申赎合计换手 {buy_sh + sell_sh:.0f} 亿份，相当于总份额的 "
          f"{(buy_sh + sell_sh) / last['yi']:.1f} 倍")

    # 增量资金的加权入场价（只算净申购那几天）
    w_price = buy_amt / buy_sh if buy_sh else float("nan")
    print(f"\n增量资金加权入场价 ≈ {w_price:.3f}（现价 {last['close']:.3f}）"
          f" ⇒ 相对 {(last['close'] / w_price - 1) * 100:+.1f}%")
    cost_scale = w_price * last["yi"]
    print(f"  以该均价计，855 亿份的建仓成本 ≈ {cost_scale:.0f} 亿元，市值 {last['yi'] * last['close']:.0f} 亿元"
          f"，浮亏 ≈ {last['yi'] * (last['close'] - w_price):.0f} 亿元")

    # 分价位看份额是在哪一档进来的
    bands = [(0, 0.6), (0.6, 0.8), (0.8, 1.0), (1.0, 1.2), (1.2, 2.0)]
    print("\n净申购发生在哪些价位（亿元）：")
    for lo, hi in bands:
        seg = inflow.filter((pl.col("close") >= lo) & (pl.col("close") < hi))
        share = seg["d_sh"].sum() / 1e8
        amt = seg["flow_yi"].sum()
        if amt:
            print(f"  {lo:.1f}~{hi:.1f} 元：{share:>6.1f} 亿份 / {amt:>6.0f} 亿元")

    # 换手率：日均成交额 / 规模
    amt = (px.with_columns((pl.col("close") * 0).alias("z")))
    daily_amt = (load_adjusted(ROOT / "data")
                 .filter(pl.col("symbol") == SYMBOL)
                 .select(["date", "close", "volume"])
                 .with_columns((pl.col("close") * pl.col("volume") / 1e8).alias("amt_yi")))
    recent = daily_amt.tail(60)
    print(f"\n近 60 日：日均成交额 {recent['amt_yi'].mean():.0f} 亿元 / 规模 "
          f"{last['yi'] * last['close']:.0f} 亿元 ⇒ 日换手 {recent['amt_yi'].mean() / (last['yi'] * last['close']):.1%}"
          f"，年化 ≈ {recent['amt_yi'].mean() / (last['yi'] * last['close']) * 250:.0f} 倍")


if __name__ == "__main__":
    main()
