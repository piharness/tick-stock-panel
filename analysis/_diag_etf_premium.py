"""ETF 日频折溢价两年回测（不依赖 QMT）。

数据源：
- 价格：腾讯不复权日 K（web.ifzq.gtimg.cn/appstock/app/kline/kline）
- 净值：东财历史净值（akshare fund_exchange_nav_hist_em）

必须用**不复权**价格配**单位净值**，前复权会在分红日造出假折价。

输出：data/etf_iopv/etf_premium.parquet
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "etf_iopv"
OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, "D:/DSH/_vendor_ak")

START, END = "2024-01-01", "2026-12-11"
TOP_N = int(sys.argv[1]) if len(sys.argv) > 1 else 30

# ---- 标的池：本地 ETF 日K 里 2026 年成交额最大的 N 只 ----
enr = (
    pl.scan_parquet(str(ROOT / "data" / "kline_etf_enriched" / "date=*" / "part.parquet"))
    .select("symbol", "date", "amount")
    .filter(pl.col("date") >= pl.date(2026, 9, 1))
    .group_by("symbol")
    .agg(pl.col("amount").sum().alias("amt"))
    .sort("amt", descending=True)
    .head(TOP_N * 2)
    .collect()
)
MONEY = ("511", "159001", "159003", "159005", "159201", "159210")
codes = [c for c in enr["symbol"].to_list() if not c.startswith("511")
         and c[:6] not in MONEY][:TOP_N]
print(f"池子 {len(codes)} 只: {codes[:6]} ...", flush=True)


def tx_key(sym: str) -> str:
    num, mk = sym.split(".")
    return f"{mk.lower()}{num}"


def tx_price(sym: str) -> pl.DataFrame:
    key = tx_key(sym)
    p = f"{key},day,{START},{END},720"
    url = f"https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={p}"
    try:
        obj = json.loads(urllib.request.urlopen(
            urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=15).read())
        node = obj["data"][key]
        if not isinstance(node, dict):
            raise TypeError(f"unexpected node {type(node)}")
        k = node.get("day") or node.get("qfqday")
        if not k:
            raise ValueError("empty kline")
    except Exception as e:  # noqa: BLE001
        print(f"  price {sym} err {type(e).__name__} {e}", flush=True)
        return pl.DataFrame()
    rows = [{"symbol": sym, "date": r[0], "open": float(r[1]), "close": float(r[2]),
             "high": float(r[3]), "low": float(r[4]), "volume": float(r[5])} for r in k]
    return pl.DataFrame(rows).with_columns(pl.col("date").str.to_date())


def em_nav(sym: str) -> pl.DataFrame:
    import akshare as ak  # noqa: PLC0415
    try:
        df = ak.fund_exchange_nav_hist_em(fund=sym[:6], start_date=START.replace("-", ""),
                                          end_date=END.replace("-", ""))
    except Exception as e:  # noqa: BLE001
        print(f"  nav {sym} err {type(e).__name__} {str(e)[:80]}", flush=True)
        return pl.DataFrame()
    if df is None or len(df) == 0:
        return pl.DataFrame()
    return pl.from_pandas(df).select(
        pl.col("净值日期").alias("date"),
        pl.col("单位净值").cast(pl.Float64).alias("nav"),
    ).with_columns(pl.col("date").cast(pl.Date), pl.lit(sym).alias("symbol"))


px, nav = [], []
for i, c in enumerate(codes):
    p = tx_price(c)
    if p.height:
        px.append(p)
    time.sleep(0.4)
    n = em_nav(c)
    if n.height:
        nav.append(n)
    if i % 5 == 0:
        print(f"  {i}/{len(codes)} px={sum(x.height for x in px)} nav={sum(x.height for x in nav)}", flush=True)

px_df = pl.concat(px) if px else pl.DataFrame()
nav_df = pl.concat(nav) if nav else pl.DataFrame()
print(f"price {px_df.height}  nav {nav_df.height}", flush=True)

if px_df.height and nav_df.height:
    j = px_df.join(nav_df, on=["symbol", "date"], how="inner").filter(
        (pl.col("nav") > 0) & (pl.col("close") > 0)
    ).with_columns(
        ((pl.col("close") / pl.col("nav") - 1) * 1e4).alias("premium_bp")
    ).sort(["symbol", "date"])
    j.write_parquet(OUT / "etf_premium.parquet")
    px_df.write_parquet(OUT / "etf_price.parquet")
    nav_df.write_parquet(OUT / "etf_nav.parquet")
    print(f"wrote {j.height} rows, {j['symbol'].n_unique()} 只, "
          f"{j['date'].min()} ~ {j['date'].max()}", flush=True)
    print(j.group_by("symbol").agg(
        pl.col("premium_bp").mean().alias("mean"),
        pl.col("premium_bp").std().alias("sd"),
        pl.len().alias("n")).sort("mean").tail(8))
