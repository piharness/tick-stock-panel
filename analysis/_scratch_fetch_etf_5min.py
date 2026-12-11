"""Fetch ETF 5-min bars (sina) for the market-making execution study.

Local `kline_5min` has stocks only; `kline_etf_minute` is empty. Sina gives ~41 trading
days of 5-min bars per ETF, enough to *calibrate* a fill/markout model (not to backtest a
strategy over years). Output: data/.scratch/mm5/<sym>.parquet
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, "D:/DSH/_vendor_ak")
import akshare as ak  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "data" / ".scratch" / "mm5"
OUT.mkdir(parents=True, exist_ok=True)

SYMS = {
    "512400.SH": "sh512400",  # 有色
    "515220.SH": "sh515220",  # 煤炭
    "510300.SH": "sh510300",  # 沪深300
    "510500.SH": "sh510500",  # 中证500
    "159915.SZ": "sz159915",  # 创业板
    "588000.SH": "sh588000",  # 科创50
    "513310.SH": "sh513310",  # 中韩半导体 T+0
    "515450.SH": "sh515450",  # 红利低波
    "512200.SH": "sh512200",  # 地产
    "159819.SZ": "sz159819",  # 计算机
}

for sym, code in SYMS.items():
    try:
        df = ak.stock_zh_a_hist_min_sina(symbol=code, period="5", adjust="")
        df = df.rename(columns={"day": "dt"})
        df["dt"] = pd.to_datetime(df["dt"])
        df = df.sort_values("dt").drop_duplicates("dt").reset_index(drop=True)
        df.to_parquet(OUT / f"{sym}.parquet", index=False)
        print(f"{sym} n={len(df):5d} {df.dt.min()} .. {df.dt.max()}")
    except Exception as exc:  # noqa: BLE001
        print(f"{sym} FAIL {type(exc).__name__}: {str(exc)[:120]}")
    time.sleep(0.6)
