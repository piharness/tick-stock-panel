"""002507.SZ 第二段：财务口径校正、同业对比、估值回放、相对强弱的可证伪检验。"""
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
SHARES = 1153719028

pd = None


def show(df: pl.DataFrame, n: int = 40):
    print(df.to_pandas().to_string(index=False, max_rows=n))


def cum_quarters(inc: pl.DataFrame) -> pl.DataFrame:
    d = inc.filter(pl.col("period_end").str.slice(5, 2).is_in(["03", "06", "09", "12"])).sort("period_end")
    d = d.with_columns(
        pl.col("period_end").str.slice(0, 4).cast(pl.Int32).alias("y"),
        pl.col("period_end").str.slice(5, 2).cast(pl.Int32).alias("m"),
    )
    return d


def ttm_latest(inc: pl.DataFrame) -> dict[str, float]:
    """年 + 本期累计 - 去年同期累计；若最新为年报则直接用年报。"""
    cols = ["revenue", "net_income_attributable", "operating_cost", "selling_expense"]
    out = {}
    inc = cum_quarters(inc)
    last = inc.tail(1)
    if last.height == 0:
        return {c: float("nan") for c in cols}
    pe = last["period_end"][0]
    y, m = int(pe[:4]), int(pe[5:7])
    for c in cols:
        v_last = last[c][0]
        if m == 12:
            out[c] = v_last
            continue
        annual = inc.filter((pl.col("y") == y - 1) & (pl.col("m") == 12))
        prev = inc.filter((pl.col("period_end") == f"{y-1}-{pe[5:]}"))
        if annual.height == 0 or prev.height == 0 or v_last is None or prev[c][0] is None or annual[c][0] is None:
            out[c] = float("nan")
        else:
            out[c] = annual[c][0] + v_last - prev[c][0]
    out["period_end"] = pe
    return out


def main():
    # ---------- 1. 财务口径 ----------
    inc = pl.read_parquet(HERE / "income.parquet")
    q = cum_quarters(inc)
    print("==== 累计口径（亿元） 2024Q1 → 2026Q3 ====")
    t = q.filter(pl.col("y") >= 2024).select(
        ["period_end", "revenue", "net_income_attributable", "operating_cost", "selling_expense", "admin_expense", "rd_expense"]
    )
    t = t.with_columns([(pl.col(c) / 1e8).round(3).alias(c + "_y") for c in
                        ["revenue", "net_income_attributable", "operating_cost", "selling_expense", "admin_expense", "rd_expense"]])
    show(t.select([c for c in t.columns if c.endswith("_y") or c == "period_end"]))

    print("\n==== 年度（亿元）====")
    a = q.filter(pl.col("m") == 12).filter(pl.col("y") >= 2016).with_columns(
        (pl.col("revenue") / 1e8).round(2).alias("营收"),
        (pl.col("net_income_attributable") / 1e8).round(2).alias("归母"),
        ((1 - pl.col("operating_cost") / pl.col("revenue")) * 100).round(1).alias("毛利率%"),
        (pl.col("net_income_attributable") / pl.col("revenue") * 100).round(1).alias("净利率%"),
        (pl.col("selling_expense") / pl.col("revenue") * 100).round(1).alias("销售费率%"),
        (pl.col("revenue") / pl.col("revenue").shift(1) * 100 - 100).round(1).alias("营收同比%"),
        (pl.col("net_income_attributable") / pl.col("net_income_attributable").shift(1) * 100 - 100).round(1).alias("归母同比%"),
    )
    show(a.select(["y", "营收", "归母", "毛利率%", "净利率%", "销售费率%", "营收同比%", "归母同比%"]))

    # 每股指标与分红
    print("\n==== 每股与分红（年度）====")
    bal = pl.read_parquet(HERE / "balance.parquet").sort("period_end")
    print("最新资产负债表（2026-09-30）:")
    print(bal.tail(1).to_dicts()[0])
    ann_bal = bal.filter(pl.col("period_end").str.slice(5, 2) == "12").filter(pl.col("period_end") > "2020")
    print("\n年末净资产（亿元）与 ROE:")
    show(ann_bal.select(["period_end", "total_equity", "total_assets", "total_current_assets", "cash_and_equivalents"]).with_columns(
        (pl.col("total_equity") / 1e8).round(2), (pl.col("total_assets") / 1e8).round(2),
        (pl.col("total_current_assets") / 1e8).round(2), (pl.col("cash_and_equivalents") / 1e8).round(2)))

    # ---------- 2. 同业 ----------
    print("\n==== 同业对比 ====")
    peers = pl.read_parquet(HERE / "peer_list.parquet")
    inc_all = pl.read_parquet(DATA / "financials" / "income" / "part.parquet")
    bal_all = pl.read_parquet(DATA / "financials" / "balance_sheet" / "part.parquet")
    instr = pl.read_parquet(DATA / "instruments" / "instruments.parquet")
    lastday = sorted(glob.glob(str(DATA / "kline_daily" / "date=2026-12" / "part.parquet")))[0]
    px_last = pl.read_parquet(lastday).filter(pl.col("date") == pl.col("date").max())

    rows = []
    for s in peers["symbol"].to_list():
        i = inc_all.filter(pl.col("symbol") == s)
        if i.height == 0:
            continue
        ttm = ttm_latest(i)
        last = q_last = i.sort("period_end").tail(1).to_dicts()[0]
        pe = last["period_end"]
        y, m = int(pe[:4]), int(pe[5:7])
        prev_same = i.filter(pl.col("period_end") == f"{y-1}-{pe[5:]}")
        rev_g = None
        np_g = None
        if prev_same.height and last["revenue"] and prev_same["revenue"][0]:
            rev_g = last["revenue"] / prev_same["revenue"][0] - 1
        if prev_same.height and last["net_income_attributable"] and prev_same["net_income_attributable"][0]:
            np_g = last["net_income_attributable"] / prev_same["net_income_attributable"][0] - 1
        bb = bal_all.filter(pl.col("symbol") == s).sort("period_end").tail(1)
        eq = bb["total_equity"][0] if bb.height else None
        p = px_last.filter(pl.col("symbol") == s)
        if p.height == 0:
            continue
        close = p["close"][0]
        sh = instr.filter(pl.col("symbol") == s)["total_shares"]
        shares = sh[0] if sh.len() and sh[0] else None
        if not shares or not eq:
            continue
        mcap = close * shares
        rows.append({
            "symbol": s,
            "名称": peers.filter(pl.col("symbol") == s)["股票简称"][0],
            "收盘": close,
            "总市值(亿)": round(mcap / 1e8, 1),
            "PE_TTM": round(mcap / ttm["net_income_attributable"], 1) if ttm["net_income_attributable"] and ttm["net_income_attributable"] > 0 else None,
            "PB": round(mcap / eq, 2),
            "PS_TTM": round(mcap / ttm["revenue"], 2) if ttm["revenue"] else None,
            "ROE_TTM%": round(ttm["net_income_attributable"] / eq * 100, 1),
            "营收同比%": round(rev_g * 100, 1) if rev_g is not None else None,
            "净利同比%": round(np_g * 100, 1) if np_g is not None else None,
            "报告期": pe,
        })
    pf = pl.DataFrame(rows).sort("总市值(亿)", descending=True)
    show(pf)
    pf.write_csv(HERE / "peers_snapshot.csv")

    # ---------- 3. 估值回放 ----------
    print("\n==== 估值回放：低估值状态的历史前瞻收益 ====")
    price = pl.read_parquet(HERE / "price_full.parquet").sort("date")
    pv = price.select(["date", "close", "close_qfq"]).with_columns(
        (1 + pl.col("close_qfq").pct_change().fill_null(0)).cum_prod().alias("tr")
    )
    panel = pl.read_parquet(ASHARE / "panel" / f"{CODE}.parquet").with_columns(pl.col("date").cast(pl.Date))
    v = panel.select(["date", "pe_ttm", "pb"]).sort("date")
    df = pv.join(v, on="date", how="left").sort("date")
    print("估值列缺失日期数:", df["pb"].null_count(), " / ", df.height)

    for horizon in (60, 120, 250):
        df = df.with_columns((pl.col("tr").shift(-horizon) / pl.col("tr") - 1).alias(f"fwd{horizon}"))

    df = df.with_columns(
        pl.col("pb").rolling_quantile(0.05, window_size=750, min_samples=250).alias("pb_p05"),
        pl.col("pb").rolling_quantile(0.5, window_size=750, min_samples=250).alias("pb_med"),
        pl.col("pb").rolling_quantile(0.05, window_size=1250, min_samples=250).alias("pb_p05_5y"),
    )
    res = []
    sub_all = df.filter(pl.col("pb").is_not_null() & (pl.col("date") >= pl.date(2013, 1, 1)))
    for label, mask in [
        ("全样本", pl.lit(True)),
        ("PB < 过去3年5%分位", pl.col("pb") <= pl.col("pb_p05")),
        ("PB < 过去5年5%分位", pl.col("pb") <= pl.col("pb_p05_5y")),
        ("PE < 15", pl.col("pe_ttm") < 15),
        ("PE 15-20", (pl.col("pe_ttm") >= 15) & (pl.col("pe_ttm") < 20)),
        ("PE 20-30", (pl.col("pe_ttm") >= 20) & (pl.col("pe_ttm") < 30)),
        ("PE > 30", pl.col("pe_ttm") >= 30),
    ]:
        d = sub_all.filter(mask)
        if d.height == 0:
            continue
        row = {"状态": label, "N": d.height}
        for h in (60, 120, 250):
            x = d[f"fwd{h}"].drop_nulls()
            row[f"{h}日均值%"] = round(x.mean() * 100, 1) if x.len() else None
            row[f"{h}日中位%"] = round(x.median() * 100, 1) if x.len() else None
            row[f"{h}日胜率%"] = round((x > 0).mean() * 100, 1) if x.len() else None
        res.append(row)
    show(pl.DataFrame(res))

    # ---------- 4. 相对强弱 ----------
    print("\n==== 相对中证消费(000932) ====")
    idx = pl.read_parquet(ASHARE / "daily" / "index" / "000932_CSI.parquet")
    print("指数列:", idx.columns, "区间:", idx["date"].min(), idx["date"].max())
    idx = idx.with_columns(pl.col("date").cast(pl.Date)).select(["date", "close"]).sort("date")
    p2 = pv.join(idx, on="date", how="left", suffix="_idx").sort("date").with_columns(pl.col("close_idx").forward_fill())
    for n, lab in [(20, "20日"), (60, "60日"), (250, "1年"), (500, "2年"), (750, "3年")]:
        s = p2.tail(1)["tr"][0] / p2["tr"][-n - 1] - 1
        i = p2.tail(1)["close_idx"][0] / p2["close_idx"][-n - 1] - 1
        print(f"{lab}: 002507 {s:.1%} vs 中证消费 {i:.1%} → 超额 {s-i:.1%}")


if __name__ == "__main__":
    main()
