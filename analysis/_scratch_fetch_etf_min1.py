"""补 ETF 1min 数据（sina，单次 1023 根 ≈ 4 个交易日）。

免费源能力边界：sina 1min 只给最近约 4 天，东财 push2 已限流且 1min 同样只给近几天，
项目内 kline_minute 只覆盖个股（5579 只，不含 ETF）。因此 1min 只能用于近期校验，
两年尺度的判定必须由日K（是否触达）与 5min（触达时刻/路径）承担。
"""
from __future__ import annotations

import time
import urllib.request
from pathlib import Path

import polars as pl

OUT = Path("data/.scratch/etf_tp/min1")
OUT.mkdir(parents=True, exist_ok=True)

SYMBOLS = [
    "510050.SH", "510300.SH", "510500.SH", "512100.SH", "588000.SH",
    "159915.SZ", "159919.SZ", "159922.SZ", "512400.SH", "512880.SH",
    "512690.SH", "515790.SH", "512010.SH", "512170.SH", "512480.SH",
    "515030.SH", "512660.SH", "512800.SH", "515220.SH", "159928.SZ",
    "159995.SZ", "515180.SH", "510880.SH", "512580.SH", "159949.SZ",
]
URL = ("https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService.getKLineData"
       "?symbol={sym}&scale=1&ma=no&datalen=1023")


def fetch(sym: str) -> pl.DataFrame:
    code, mkt = sym.split(".")
    s = ("sh" if mkt == "SH" else "sz") + code
    req = urllib.request.Request(URL.format(sym=s), headers={
        "User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn"})
    raw = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "ignore")
    start, end = raw.find("["), raw.rfind("]")
    data = pl.read_json(raw[start:end + 1].encode())
    return data.select(
        pl.lit(sym).alias("symbol"),
        pl.col("day").str.to_datetime("%Y-%m-%d %H:%M:%S").alias("datetime"),
        pl.col("open").cast(pl.Float64),
        pl.col("high").cast(pl.Float64),
        pl.col("low").cast(pl.Float64),
        pl.col("close").cast(pl.Float64),
        pl.col("volume").cast(pl.Float64),
        pl.col("amount").cast(pl.Float64),
    )


def main() -> None:
    for sym in SYMBOLS:
        fp = OUT / f"{sym}.parquet"
        try:
            df = fetch(sym)
            df.sort("datetime").write_parquet(fp)
            print(f"ok {sym} rows={df.height} {df['datetime'].min()} ~ {df['datetime'].max()}")
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL {sym} {type(exc).__name__} {exc}")
        time.sleep(0.6)


if __name__ == "__main__":
    main()
