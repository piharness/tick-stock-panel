"""逐券抓东财可转债价值分析（转股价值/纯债价值/转股溢价率），落缓存。

缓存 data/cb/raw/{code}.parquet，重复运行自动跳过（可断点续跑）。
东财接口偶发限流：失败重试 3 次、指数退避；单券失败记入 data/cb/fetch_failed.csv 不中断全量。
用法：
    backend/.venv/Scripts/python.exe analysis/_cb_fetch_conv_value.py            # 全量
    backend/.venv/Scripts/python.exe analysis/_cb_fetch_conv_value.py --limit 5 # 测试
    backend/.venv/Scripts/python.exe analysis/_cb_fetch_conv_value.py --codes 113503,113615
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
RAW_DIR = ROOT / "data" / "cb" / "raw"
FAILED = ROOT / "data" / "cb" / "fetch_failed.csv"


def fetch_one(code: str) -> pd.DataFrame:
    df = ak.bond_cb_value_analysis_em(symbol=code)
    if df is None or df.empty:
        return pd.DataFrame()
    df = df.rename(columns={"日期": "date", "收盘价": "close", "纯债价值": "pure_value",
                            "转股价值": "conv_value", "纯债溢价率": "pure_premium",
                            "转股溢价率": "conv_premium"})
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["code"] = code
    for c in ("close", "pure_value", "conv_value", "pure_premium", "conv_premium"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df[["code", "date", "close", "pure_value", "conv_value", "pure_premium", "conv_premium"]]


def _fetch_with_retry(code: str, retries: int = 3) -> pd.DataFrame:
    for i in range(retries):
        try:
            df = fetch_one(code)
            return df
        except Exception as e:  # noqa: BLE001
            wait = 2 ** i * 3
            print(f"  [{code}] retry {i + 1}/{retries} {type(e).__name__}: {str(e)[:60]} → sleep {wait}s")
            time.sleep(wait)
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--codes", type=str, default="", help="逗号分隔，只抓指定代码")
    ap.add_argument("--sleep", type=float, default=0.5)
    args = ap.parse_args()

    uni = pd.read_parquet(UNIVERSE)
    if args.codes:
        codes = [c.strip().zfill(6) for c in args.codes.split(",") if c.strip()]
    else:
        codes = uni["code"].tolist()
        if args.limit:
            codes = codes[: args.limit]

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    failed = []
    ok = skip = empty = 0
    t0 = time.time()
    for i, code in enumerate(codes, 1):
        p = RAW_DIR / f"{code}.parquet"
        if p.exists():
            skip += 1
            continue
        df = _fetch_with_retry(code)
        if df is None:
            failed.append(code)
        elif df.empty:
            empty += 1
        else:
            df.to_parquet(p, index=False)
            ok += 1
        if i % 20 == 0:
            el = time.time() - t0
            rate = el / max(1, i)
            print(f"[{i}/{len(codes)}] ok={ok} skip={skip} empty={empty} fail={len(failed)} "
                  f"({rate:.2f}s/券, 剩 ~{rate * (len(codes) - i) / 60:.0f}min)")
        time.sleep(args.sleep)

    if failed:
        pd.Series(failed, name="code").to_csv(FAILED, index=False)
    print(f"\n完成：新增 {ok} / 跳过 {skip} / 空 {empty} / 失败 {len(failed)}")
    if failed:
        print(f"失败清单 → {FAILED.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
