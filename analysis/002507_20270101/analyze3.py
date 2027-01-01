"""002507.SZ 第三段：回报率、ROE、分红率、FCF、基准对比、情景表。"""
from __future__ import annotations

import glob
from pathlib import Path

import polars as pl

ROOT = Path(r"D:\DSH\tick-stock-panel")
DATA = ROOT / "data"
ASHARE = Path(r"D:\DSH\A-Share\Data")
HERE = Path(__file__).resolve().parent
CODE = "002507"
SHARES = 1153719028


def main():
    px = pl.read_parquet(HERE / "price_full.parquet").sort("date")
    p = px.with_columns((1 + pl.col("close_qfq").pct_change().fill_null(0)).cum_prod().alias("tr"))
    close_now = p["close"][-1]
    close_2025 = p.filter(pl.col("date") < pl.date(2026, 1, 1))["close"][-1]
    print("2025年末收盘", close_2025, " 2026年末", close_now)
    print(f"2026 价格 {(close_now/close_2025-1):.2%}  含息 {(p['tr'][-1]/p.filter(pl.col('date')<pl.date(2026,1,1))['tr'][-1]-1):.2%}")

    for n, lab in [(20, "20日"), (60, "60日"), (120, "120日"), (250, "250日"), (750, "3年"), (1250, "5年")]:
        ta = p["tr"][-1] / p["tr"][-n - 1] - 1
        print(f"近{lab}: {ta:.2%}")

    # 基准
    idx = pl.read_parquet(ASHARE / "daily" / "index" / "000932_CSI.parquet").with_columns(pl.col("date").cast(pl.Date)).sort("date")
    idx = idx.select(["date", "close"]).rename({"close": "idx"})
    fs = sorted(glob.glob(str(DATA / "kline_index_daily" / "date=2026-1[12]-*" / "part.parquet")))
    lf = pl.scan_parquet(fs, extra_columns="ignore", cast_options=pl.ScanCastOptions(integer_cast="allow-float"))
    ext = lf.filter(pl.col("symbol") == "000932.SH").collect().sort("date").with_columns(pl.col("date").cast(pl.Date)).select(["date", "close"])
    ext = ext.rename({"close": "idx"}).filter(pl.col("date") > idx["date"].max())
    idx_all = pl.concat([idx, ext]).sort("date")
    m = p.join(idx_all, on="date", how="left", suffix="_i").sort("date").with_columns(pl.col("idx").forward_fill())

    for n, lab in [(20, "20日"), (60, "60日"), (120, "120日"), (250, "250日"), (750, "3年")]:
        s = m["tr"][-1] / m["tr"][-n - 1] - 1
        b = m["idx"][-1] / m["idx"][-n - 1] - 1
        print(f"{lab}: 股票 {s:.1%} vs 中证消费 {b:.1%} 超额 {s-b:+.1%}")

    i25 = m.filter(pl.col("date") < pl.date(2026, 1, 1))["idx"][-1]
    print(f"2026 中证消费 {m['idx'][-1]/i25-1:.2%}")

    # ROE / 分红
    inc = pl.read_parquet(HERE / "income.parquet")
    bal = pl.read_parquet(HERE / "balance.parquet")
    cf = pl.read_parquet(HERE / "cashflow.parquet")
    ann_i = inc.filter(pl.col("period_end").str.slice(5, 2) == "12").sort("period_end")
    ann_b = bal.filter(pl.col("period_end").str.slice(5, 2) == "12").sort("period_end")
    ann_c = cf.filter(pl.col("period_end").str.slice(5, 2) == "12").sort("period_end")
    a = ann_i.select(["period_end", "revenue", "net_income_attributable"]).join(
        ann_b.select(["period_end", "total_equity", "total_assets"]), on="period_end"
    ).join(ann_c.select(["period_end", "net_operating_cash_flow", "capex"]), on="period_end").sort("period_end")
    a = a.with_columns(
        (pl.col("total_equity") + pl.col("total_equity").shift(-1)).alias("_next"),  # 占位，下面手算
    )
    rows = a.to_dicts()
    out = []
    for i, r in enumerate(rows):
        prev_eq = rows[i - 1]["total_equity"] if i > 0 else None
        roe = None
        if prev_eq:
            roe = r["net_income_attributable"] / ((prev_eq + r["total_equity"]) / 2)
        fcf = None
        if r["net_operating_cash_flow"] is not None and r["capex"] is not None:
            fcf = r["net_operating_cash_flow"] - r["capex"]
        out.append({
            "年": r["period_end"][:4],
            "营收(亿)": round(r["revenue"] / 1e8, 2),
            "归母(亿)": round(r["net_income_attributable"] / 1e8, 2),
            "ROE%": round(roe * 100, 1) if roe else None,
            "经营现金流(亿)": round(r["net_operating_cash_flow"] / 1e8, 2),
            "资本开支(亿)": round(r["capex"] / 1e8, 2),
            "FCF(亿)": round(fcf / 1e8, 2) if fcf else None,
            "年末净资产(亿)": round(r["total_equity"] / 1e8, 2),
        })
    print()
    print(pl.DataFrame(out).to_pandas().to_string(index=False))

    # 情景表
    print("\n==== 情景：2026 年 EPS 与估值 ====")
    ttm = 7.0896e8
    eps_ttm = ttm / SHARES
    print(f"TTM 归母 7.09亿 → EPS {eps_ttm:.3f}，收盘价 {close_now}，PE {close_now/eps_ttm:.1f}")
    print(f"市值 {close_now*SHARES/1e8:.1f} 亿；每股净资产 {9110211863.26/SHARES:.3f}，PB {close_now/(9110211863.26/SHARES):.2f}")
    for eps in (0.55, 0.60, 0.615, 0.65, 0.70):
        for pe in (15, 18, 20, 22):
            print(f"  EPS {eps:.3f} × PE {pe} = {eps*pe:.2f} 元", end="  ")
        print()
    print("\n股息情景（按 60%-65% 分红率）:")
    for eps in (0.55, 0.60, 0.615, 0.65):
        dps = eps * 0.62
        print(f"  EPS {eps:.3f} → DPS {dps:.3f} → 12.10 元对应股息率 {dps/close_now:.2%}")

    # 年末交易特征
    d26 = px.filter(pl.col("date") >= pl.date(2026, 1, 1))
    print("\n2026 振幅:", f"最高 {d26['high'].max()} 最低 {d26['low'].min()}")
    print("2026 日均成交额(亿):", round(d26["amount"].mean() / 1e8, 2))
    print("近60日日均成交额(亿):", round(px.tail(60)["amount"].mean() / 1e8, 2))
    print("12月日均成交额(亿):", round(px.filter(pl.col('date') >= pl.date(2026,12,1))["amount"].mean() / 1e8, 2))


if __name__ == "__main__":
    main()
