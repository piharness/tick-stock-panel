"""Fetch long-history index daily bars for regime analog study (scratch).

Sina index daily via akshare (D:/DSH/_vendor_ak). Output: data/.scratch/analog/idx/<sym>.parquet
Not part of the repo pipeline; scratch only.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, "D:/DSH/_vendor_ak")
import akshare as ak  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "data" / ".scratch" / "analog" / "idx"
OUT.mkdir(parents=True, exist_ok=True)

SYMS = {
    "000300.SH": "sh000300",  # 沪深300
    "000905.SH": "sh000905",  # 中证500
    "000852.SH": "sh000852",  # 中证1000
    "000016.SH": "sh000016",  # 上证50
    "399006.SZ": "sz399006",  # 创业板指
    "000688.SH": "sh000688",  # 科创50
    "000922.SH": "sh000922",  # 中证红利
    "000819.SH": "sh000819",  # 中证有色
    "399998.SZ": "sz399998",  # 中证煤炭
    "000932.SH": "sh000932",  # 中证消费
    "399997.SZ": "sz399997",  # 中证白酒
    "000685.SH": "sh000685",  # 科创芯片
}

for sym, code in SYMS.items():
    try:
        df = ak.index_zh_daily_sina(symbol=code)
        df["date"] = pd.to_datetime(df["date"])
        df = df.sort_values("date").reset_index(drop=True)
        df.to_parquet(OUT / f"{sym}.parquet", index=False)
        print(f"{sym:12s} {code:10s} n={len(df):5d} {df.date.min().date()} .. {df.date.max().date()}")
    except Exception as exc:  # noqa: BLE001
        print(f"{sym:12s} {code:10s} FAIL {type(exc).__name__}: {str(exc)[:120]}")
    time.sleep(0.4)
