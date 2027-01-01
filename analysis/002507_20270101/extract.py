"""002507.SZ 涪陵榨菜 —— 数据提取（只读本地 parquet，不联网）。

输出：
  daily.parquet        日线（前复权口径由 adj_factor 计算）
  financials.parquet   单季/累计财务（income）
  annual.parquet       年报口径财务汇总
  valuation_daily.parquet  PE_TTM / PB 的 point-in-time 序列
  peers.parquet        同业行情与财务快照
"""
from __future__ import annotations

import glob
import json
from pathlib import Path

import polars as pl

ROOT = Path(r"D:\DSH\tick-stock-panel")
DATA = ROOT / "data"
OUT = Path(__file__).resolve().parent
SYM = "002507.SZ"


def load_daily(sym: str) -> pl.DataFrame:
    files = sorted(glob.glob(str(DATA / "kline_daily" / "date=*" / "part.parquet")))
    lf = pl.scan_parquet(
        files,
        cast_options=pl.ScanCastOptions(integer_cast="allow-float"),
        extra_columns="ignore",
    ).filter(pl.col("symbol") == sym)
    df = lf.collect().sort("date")
    return df


def adj_series(sym: str, df: pl.DataFrame) -> pl.DataFrame:
    adj = pl.read_parquet(DATA / "adj_factor" / "all.parquet").filter(pl.col("symbol") == sym)
    adj = adj.with_columns(pl.col("trade_date").cast(pl.Date).alias("date"))
    # ex_factor: 每除权日的前收盘调整系数；后向累乘得到复权因子
    adj = adj.sort("date").with_columns(pl.col("ex_factor").cum_prod().alias("fwd_cumprod"))
    # 反向：以最新为 1 的前复权因子
    last = adj["fwd_cumprod"].last()
    adj = adj.with_columns((pl.col("fwd_cumprod") / last).alias("qfq_mult"))
    joined = df.join(adj.select(["date", "qfq_mult", "dividend", "bonus", "ex_factor"]), on="date", how="left")
    joined = joined.sort("date").with_columns(pl.col("qfq_mult").fill_null(strategy="forward").fill_null(1.0))
    out = joined.with_columns(
        (pl.col("open") * pl.col("qfq_mult")).alias("open_qfq"),
        (pl.col("high") * pl.col("qfq_mult")).alias("high_qfq"),
        (pl.col("low") * pl.col("qfq_mult")).alias("low_qfq"),
        (pl.col("close") * pl.col("qfq_mult")).alias("close_qfq"),
    )
    return out


def load_fin():
    inc = pl.read_parquet(DATA / "financials" / "income" / "part.parquet")
    bal = pl.read_parquet(DATA / "financials" / "balance_sheet" / "part.parquet")
    cf = pl.read_parquet(DATA / "financials" / "cash_flow" / "part.parquet")
    met = pl.read_parquet(DATA / "financials" / "metrics" / "part.parquet")
    shr = pl.read_parquet(DATA / "financials" / "shares" / "part.parquet")
    return inc, bal, cf, met, shr


def pit_ttm(inc_s: pl.DataFrame) -> pl.DataFrame:
    """用累计报表构造 TTM 净利润（单季差分后滚动 4 季），并带上可用日期。"""
    d = inc_s.sort("period_end").with_columns(
        pl.col("period_end").cast(pl.Utf8).str.slice(0, 10).alias("pe"),
    )
    # 只保留季末
    d = d.group_by("pe").agg(pl.col("net_income_attributable").last().alias("nia"), pl.col("announce_date").last().alias("ann")).sort("pe")
    d = d.with_columns(
        pl.col("pe").str.slice(0, 4).cast(pl.Int32).alias("y"),
        pl.col("pe").str.slice(5, 2).cast(pl.Int32).alias("m"),
    )
    d = d.filter(pl.col("m").is_in([3, 6, 9, 12]))
    # 单季值
    d = d.with_columns(pl.col("nia").diff().over("y").alias("q"))
    d = d.with_columns(
        pl.when(pl.col("m") == 3).then(pl.col("nia")).otherwise(pl.col("q")).alias("single_q")
    )
    d = d.sort("pe").with_columns(
        pl.col("single_q").rolling_sum(4).alias("ttm")
    )
    return d.select(["pe", "ann", "ttm"])


def main():
    raw = load_daily(SYM)
    daily = adj_series(SYM, raw)
    daily.write_parquet(OUT / "daily.parquet", compression="zstd")
    print("daily rows", daily.shape, daily["date"].min(), daily["date"].max())
    print(daily.tail(5).select(["date", "open", "high", "low", "close", "volume", "amount"]))

    inc, bal, cf, met, shr = load_fin()
    inc_s = inc.filter(pl.col("symbol") == SYM)
    bal_s = bal.filter(pl.col("symbol") == SYM)
    cf_s = cf.filter(pl.col("symbol") == SYM)
    met_s = met.filter(pl.col("symbol") == SYM)
    shr_s = shr.filter(pl.col("symbol") == SYM)
    inc_s.write_parquet(OUT / "income.parquet", compression="zstd")
    bal_s.write_parquet(OUT / "balance.parquet", compression="zstd")
    cf_s.write_parquet(OUT / "cashflow.parquet", compression="zstd")
    met_s.write_parquet(OUT / "metrics.parquet", compression="zstd")
    shr_s.write_parquet(OUT / "shares.parquet", compression="zstd")

    print("\nshares tail:")
    print(shr_s.sort("period_end").tail(4))

    ttm = pit_ttm(inc_s)
    print("\nTTM tail:")
    print(ttm.tail(8))

    # PIT PE：以 period_end + 可用日 对齐到交易日
    print("\nincome rows:", inc_s.shape, inc_s["period_end"].min(), inc_s["period_end"].max())

    # 同业
    peers = pl.read_parquet(DATA / "ext_data" / "ext_hy_ths" / "part.parquet")
    peers = peers.filter(pl.col("所属同花顺行业").str.contains("调味发酵品"))
    print("\npeers:")
    print(peers.select(["symbol", "股票简称", "所属同花顺行业"]))
    peers.write_parquet(OUT / "peer_list.parquet")

    meta = {
        "symbol": SYM,
        "name": "涪陵榨菜",
        "daily_rows": daily.height,
        "start": str(daily["date"].min()),
        "end": str(daily["date"].max()),
    }
    (OUT / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
