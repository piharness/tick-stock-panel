"""正股 raw 日线（未复权）—— 供下修精确识别（区分涨停）与 H2 匹配协变量。

下修 vs 涨停的判别需要正股涨幅：conv_value 跳升 + 正股涨幅<3% = 下修；conv_value 跳升 + 正股涨停 = 涨停。
akshare stock_zh_a_hist（东财，adjust='' 未复权）。缓存 data/cb/stock_raw/{symbol}.parquet，可断点续跑。
用法：backend/.venv/Scripts/python.exe analysis/_cb_fetch_stock.py [--limit N]
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analysis"))
VENDOR = Path("D:/DSH/_vendor_ak")
if str(VENDOR) not in sys.path:
    sys.path.append(str(VENDOR))

import akshare as ak  # noqa: E402

UNIVERSE = ROOT / "data" / "cb" / "universe.parquet"
OUT_DIR = ROOT / "data" / "cb" / "stock_raw"
FAILED = ROOT / "data" / "cb" / "stock_fetch_failed.csv"


def fetch_one(symbol: str) -> pd.DataFrame:
    code = symbol.split(".")[0]
    df = ak.stock_zh_a_hist(symbol=code, period="daily", start_date="20150101",
                            end_date="20261231", adjust="")
    if df is None or df.empty:
        return pd.DataFrame()
    df = df.rename(columns={"日期": "date", "开盘": "open", "收盘": "close", "最高": "high",
                            "最低": "low", "成交量": "volume", "成交额": "amount"})
    df["date"] = pd.to_datetime(df["date"])
    df["symbol"] = symbol
    return df[["symbol", "date", "close", "amount"]]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--sleep", type=float, default=0.4)
    args = ap.parse_args()

    uni = pd.read_parquet(UNIVERSE)
    syms = sorted(uni["stock_symbol"].dropna().unique().tolist())
    if args.limit:
        syms = syms[: args.limit]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ok = skip = fail = empty = 0
    for i, s in enumerate(syms, 1):
        p = OUT_DIR / f"{s}.parquet"
        if p.exists():
            skip += 1
            continue
        try:
            df = fetch_one(s)
            if df.empty:
                empty += 1
            else:
                df.to_parquet(p, index=False)
                ok += 1
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[{s}] ERR {type(e).__name__}: {str(e)[:60]}")
            if fail > 20:
                print("连续失败过多，停止（可能限流）")
                break
        if i % 50 == 0:
            print(f"[{i}/{len(syms)}] ok={ok} skip={skip} empty={empty} fail={fail}")
        time.sleep(args.sleep)
    print(f"\n完成：新增 {ok} / 跳过 {skip} / 空 {empty} / 失败 {fail}")


if __name__ == "__main__":
    main()
