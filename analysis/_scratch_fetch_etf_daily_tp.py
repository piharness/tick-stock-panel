"""拉取一篮子股票类 ETF 的 sina 日K（长历史），缓存到 data/.scratch/etf_tp/daily/。

sina 源为不复权价（除息日会有跳空），后续统计需识别除息跳空。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, "D:/DSH/_vendor_ak")

import akshare as ak  # noqa: E402
import polars as pl  # noqa: E402

OUT = Path("data/.scratch/etf_tp/daily")
OUT.mkdir(parents=True, exist_ok=True)

# 宽基 + 主流行业，全部 A 股股票型 ETF（不含跨境/债券/黄金）
SYMBOLS = [
    "510050.SH", "510300.SH", "510500.SH", "512100.SH", "588000.SH",
    "159915.SZ", "159919.SZ", "159922.SZ",
    "512400.SH", "512880.SH", "512690.SH", "515790.SH", "512010.SH",
    "512170.SH", "512480.SH", "515030.SH", "512660.SH", "512800.SH",
    "515220.SH", "159928.SZ", "159995.SZ", "515180.SH", "510880.SH",
    "512580.SH", "159949.SZ",
]


def sina_code(sym: str) -> str:
    code, mkt = sym.split(".")
    return ("sh" if mkt == "SH" else "sz") + code


def main() -> None:
    for sym in SYMBOLS:
        fp = OUT / f"{sym}.parquet"
        if fp.exists():
            print(f"skip {sym}")
            continue
        sc = sina_code(sym)
        for attempt in range(3):
            try:
                df = ak.fund_etf_hist_sina(symbol=sc)
                if df is None or len(df) == 0:
                    raise RuntimeError("empty")
                out = pl.from_pandas(df).with_columns(
                    pl.lit(sym).alias("symbol"),
                    pl.col("date").cast(pl.Utf8),
                ).select(["symbol", "date", "open", "high", "low", "close", "volume", "amount"])
                out.write_parquet(fp)
                print(f"ok {sym} rows={out.height} {out['date'].min()}~{out['date'].max()}")
                break
            except Exception as exc:  # noqa: BLE001
                print(f"retry {sym} {attempt+1}: {type(exc).__name__} {exc}")
                time.sleep(2.0)
        else:
            print(f"FAIL {sym}")
        time.sleep(0.8)


if __name__ == "__main__":
    main()
