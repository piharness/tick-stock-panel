"""002507.SZ 涪陵榨菜 —— 量化分析（本地数据，截至 2026-12-31）。"""
from __future__ import annotations

import glob
from pathlib import Path

import polars as pl

ROOT = Path(r"D:\DSH\tick-stock-panel")
DATA = ROOT / "data"
ASHARE = Path(r"D:\DSH\A-Share\Data")
HERE = Path(__file__).resolve().parent
SYM = "002507.SZ"
CODE = "002507"

pd_opts = None


def load_price_full() -> pl.DataFrame:
    """A-Share 全历史日线（2010-11-23 起，前复权）+ tick 项目补齐到 2026-12-31。"""
    a = pl.read_parquet(ASHARE / "daily" / "stock" / f"{CODE}.parquet").with_columns(
        pl.col("date").cast(pl.Date)
    )
    a = a.select(["date", "open", "high", "low", "close", "volume", "amount", "qfq_factor", "close_qfq"])
    tick = pl.read_parquet(HERE / "daily.parquet").filter(
        pl.col("date") > a["date"].max()
    ).select(["date", "open", "high", "low", "close", "volume", "amount"]).with_columns(
        pl.lit(None, dtype=pl.Float64).alias("qfq_factor"),
        pl.lit(None, dtype=pl.Float64).alias("close_qfq"),
    )

    # 价格链条：A-Share 的 close_qfq = 原价 / qfq_factor（2026-11-20 为基准，因子=1）。
    # 之后 2026-12-28 又除息 0.20 元（ex_factor=1.016543），历史前复权价需再除以该因子。
    adj = pl.read_parquet(DATA / "adj_factor" / "all.parquet").filter(pl.col("symbol") == SYM)
    adj = adj.with_columns(pl.col("trade_date").cast(pl.Date).alias("date")).sort("date")
    further = adj.filter(pl.col("date") > pl.date(2026, 11, 20))
    div_factor = 1.0
    for f in further["ex_factor"].to_list():
        div_factor *= f
    out = pl.concat([a, tick], how="vertical_relaxed").sort("date")
    out = out.with_columns(
        pl.when(pl.col("date") <= pl.date(2026, 11, 20))
        .then(pl.col("close_qfq") / div_factor)
        .otherwise(pl.col("close"))
        .alias("close_qfq")
    )
    return out


def quarterly(inc: pl.DataFrame) -> pl.DataFrame:
    d = inc.select(["period_end", "revenue", "operating_cost", "net_income_attributable",
                    "net_income", "selling_expense", "admin_expense", "rd_expense", "total_profit"]).sort("period_end")
    d = d.with_columns(
        pl.col("period_end").str.slice(0, 4).cast(pl.Int32).alias("y"),
        pl.col("period_end").str.slice(5, 2).cast(pl.Int32).alias("m"),
    ).filter(pl.col("m").is_in([3, 6, 9, 12]))
    for c in ["revenue", "operating_cost", "net_income_attributable", "net_income", "selling_expense",
              "admin_expense", "rd_expense", "total_profit"]:
        d = d.with_columns(
            pl.when(pl.col("m") == 3).then(pl.col(c)).otherwise(pl.col(c).diff().over("y")).alias("sq_" + c)
        )
    return d


def main():
    px = load_price_full()
    px.write_parquet(HERE / "price_full.parquet", compression="zstd")
    last = px.tail(1).to_dicts()[0]
    print("==== 价格 ====")
    print("最新日期", last["date"], "收盘", last["close"], " 区间", px["date"].min(), "→", px["date"].max())

    # 总回报（前复权）
    p = px.with_columns(pl.col("close_qfq").pct_change().alias("ret")).with_columns(
        (1 + pl.col("ret").fill_null(0)).cum_prod().alias("tr")
    )
    def tr_ret(n_days: int) -> float:
        t = p.tail(1)["tr"].item()
        if len(p) <= n_days + 1:
            return float("nan")
        return t / p["tr"][-n_days - 2] - 1

    ytd = p.filter(pl.col("date") >= pl.date(2026, 1, 1))
    print(f"2026 YTD 价格收益: {last['close'] / p.filter(pl.col('date') < pl.date(2026,1,1)).tail(1)['close'].item() - 1:.2%}")
    print(f"2026 YTD 含息收益: {tr_ret(len(ytd)-1):.2%}")
    for n, label in [(5, "5日"), (20, "20日"), (60, "60日"), (120, "120日"), (250, "1年"), (750, "3年"), (1250, "5年")]:
        print(f"近{label}: {tr_ret(n):.2%}")
    print(f"上市至今累计: {p['tr'][-1] / p['tr'][0] - 1:.1%}  年化: {((p['tr'][-1]/p['tr'][0]) ** (252/len(p)) - 1):.2%}")

    # 高点回撤
    runmax = p["close"].cum_max()
    dd = (p["close"] / runmax - 1)
    hi = p.sort("close", descending=True).head(1).to_dicts()[0]
    print("历史最高收盘", hi["close"], hi["date"], " 当前距最高", f"{last['close']/hi['close']-1:.1%}")
    lo52 = p.filter(pl.col("date") >= pl.date(2025, 12, 31))["close"].min()
    print("近一年最低", lo52, " 当前位置", f"{(last['close']-lo52)/(hi['close']-lo52):.1%} 分位")
    print("区间最大回撤", f"{dd.min():.1%}")

    # 波动
    r = p["ret"].drop_nulls()
    print(f"年化波动(全历史) {r.std()*252**0.5:.2%}  近250日 {r.tail(250).std()*252**0.5:.2%}")

    # 成交量
    print("近5日均量", px.tail(5)["volume"].mean(), " 近60日均量", px.tail(60)["volume"].mean())

    # ===== 估值 =====
    print("\n==== 估值 ====")
    panel = pl.read_parquet(ASHARE / "panel" / f"{CODE}.parquet").with_columns(pl.col("date").cast(pl.Date))
    v = panel.select(["date", "close", "total_mcap", "total_shares", "pe_ttm", "pb", "ps", "div_yield", "PARENT_NETPROFIT_ttm"]).sort("date")

    # 2026-10-16 之后手工接续：TTM 用 Q3 已披露口径
    ttm_q3 = 7.0896e8
    shares = 1153719028
    ext = px.filter(pl.col("date") > v["date"].max()).select(["date", "close"]).with_columns(
        (pl.col("close") * shares).alias("total_mcap"),
        (pl.col("close") * shares / ttm_q3).alias("pe_ttm"),
    )
    print("估值序列末端（A-Share panel）:")
    print(v.tail(3))
    print("接续段:")
    print(ext.tail(5))

    pe_now = ext.tail(1)["pe_ttm"].item()
    all_pe = pl.concat([v.select(["date", "pe_ttm"]), ext.select(["date", "pe_ttm"])]).drop_nulls()
    print(f"\n当前 PE(TTM) {pe_now:.2f}（按 2026Q3 TTM 净利 {ttm_q3/1e8:.2f} 亿）")
    for label, start in [("2016年以来", 2016), ("近5年", 2022), ("近3年", 2024)]:
        sub = all_pe.filter(pl.col("date") >= pl.date(start, 1, 1))["pe_ttm"]
        print(f"  {label}: 分位 {(sub < pe_now).mean():.1%}  中位数 {sub.median():.1f}  10%分位 {sub.quantile(0.1):.1f}  90%分位 {sub.quantile(0.9):.1f}  最低 {sub.min():.1f}")

    # PB
    bps = None
    bal = pl.read_parquet(HERE / "balance.parquet").sort("period_end")
    print("\n最新资产负债表:", bal.tail(1).select(["period_end", "total_assets", "total_equity", "total_liabilities", "cash_and_equivalents", "accounts_receivable", "inventory"]).to_dicts())
    eq = bal.tail(1)["total_equity"].item()
    bps = eq / shares
    print(f"BPS={bps:.3f}  PB={last['close']/bps:.3f}")
    pb_series = v["pb"].drop_nulls()
    print(f"PB 历史: 中位 {pb_series.median():.2f}  10% {pb_series.quantile(0.1):.2f}  90% {pb_series.quantile(0.9):.2f}  最低 {pb_series.min():.2f}  最高 {pb_series.max():.2f}  当前分位 {(pb_series < last['close']/bps).mean():.1%}")

    # 股息
    adj = pl.read_parquet(DATA / "adj_factor" / "all.parquet").filter(pl.col("symbol") == SYM)
    print("\n近年分红（每股）:")
    print(adj.sort("trade_date").select(["trade_date", "dividend", "bonus", "ex_factor"]).tail(8))
    dps_ttm = 0.20 + 0.22 + 0.20
    print(f"滚动12个月现金分红 {dps_ttm:.2f} 元/股 → 股息率 {dps_ttm/last['close']:.2%}")

    # ===== 财务 =====
    inc = pl.read_parquet(HERE / "income.parquet")
    q = quarterly(inc)
    print("\n==== 单季财务（亿元）====")
    show = q.filter(pl.col("y") >= 2023).select([
        "period_end", "sq_revenue", "sq_operating_cost", "sq_net_income_attributable",
        "sq_selling_expense", "sq_admin_expense", "sq_rd_expense",
    ]).with_columns([(pl.col(c) / 1e8).round(3).alias(c[3:]) for c in [
        "sq_revenue", "sq_operating_cost", "sq_net_income_attributable", "sq_selling_expense", "sq_admin_expense", "sq_rd_expense"]])
    print(show)
    print("\n单季同比（%）:")
    qq = q.with_columns(
        (pl.col("sq_revenue") / pl.col("sq_revenue").shift(4) - 1).alias("rev_yoy"),
        (pl.col("sq_net_income_attributable") / pl.col("sq_net_income_attributable").shift(4) - 1).alias("np_yoy"),
    )
    print(qq.filter(pl.col("y") >= 2024).select(["period_end", "rev_yoy", "np_yoy"]).to_pandas().to_string(index=False))

    annual = q.filter(pl.col("m") == 12).with_columns(
        (pl.col("sq_net_income_attributable") / pl.col("sq_revenue")).alias("npm"),
        (1 - pl.col("sq_operating_cost") / pl.col("sq_revenue")).alias("gm"),
        (pl.col("sq_selling_expense") / pl.col("sq_revenue")).alias("sell_ratio"),
    )
    print("\n==== 年度（亿元）====")
    print(annual.filter(pl.col("y") >= 2018).select([
        "y", "sq_revenue", "sq_net_income_attributable", "gm", "npm", "sell_ratio"]).with_columns(
        (pl.col("sq_revenue") / 1e8).round(2), (pl.col("sq_net_income_attributable") / 1e8).round(2),
        (pl.col("gm") * 100).round(1), (pl.col("npm") * 100).round(1), (pl.col("sell_ratio") * 100).round(1)))

    # 现金流
    cf = pl.read_parquet(HERE / "cashflow.parquet").sort("period_end")
    print("\n现金流（年度，亿元）:")
    print(cf.filter(pl.col("period_end").str.slice(5, 2) == "12").tail(6).select(
        ["period_end", "net_operating_cash_flow", "capex", "net_financing_cash_flow", "pay_dividends_profits_interest_cash"]
    ).with_columns([(pl.col(c) / 1e8).round(2) for c in
                    ["net_operating_cash_flow", "capex", "net_financing_cash_flow", "pay_dividends_profits_interest_cash"]]))

    print("\n最新三季报现金流:", cf.tail(1).to_dicts()[0])

    # 股东户数
    hn = pl.read_parquet(DATA / "shareholder" / "holder_num" / "part.parquet").filter(
        pl.col("code").cast(pl.Utf8).str.contains(CODE)).sort("period_end")
    print("\n股东户数:")
    print(hn.tail(10).select(["period_end", "HOLDER_NUM", "HOLDER_NUM_RATIO", "AVG_MARKET_CAP"]))


if __name__ == "__main__":
    main()
