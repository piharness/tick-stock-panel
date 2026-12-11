"""抓 599 个指数名录的 5 年日线（新浪源），用于算 5 年回归锚。

为什么走新浪而不是东财：
  东财 push2 接口对本机 IP 限流（首次 5 分钟恢复，反复触发可能 40 分钟以上），
  且 akshare 1.20.44 起 `index_zh_a_hist` 更名 `index_zh_hist_em`,旧写法直接报错。
  新浪 `index_zh_daily_sina` 稳定、无 key、每只约 1.3s。

口径：
  - 从 2021-01-01 起裁剪（锚要 5 年，接口返回全历史，本地裁）。
  - 每只一个 parquet：data/index_daily_5y/symbol=000300.SH/part.parquet
  - 已存在且行数 > 0 的跳过（断点续传）。失败记入 _failed.json，不中断。

用法：
    backend/.venv/Scripts/python.exe analysis/_fetch_index_5y.py --take 5
    backend/.venv/Scripts/python.exe analysis/_fetch_index_5y.py
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
VENDOR = Path("D:/DSH/_vendor_ak")
OUT = ROOT / "data" / "index_daily_5y"
FAILED = OUT / "_failed.json"
START = "2021-01-01"


def ensure_ak():
    if str(VENDOR) not in sys.path:
        sys.path.append(str(VENDOR))
    import akshare as ak
    return ak


def sina_symbol(symbol: str) -> str | None:
    code, _, mkt = symbol.partition(".")
    if mkt == "SH":
        return f"sh{code}"
    if mkt == "SZ":
        return f"sz{code}"
    if mkt == "BJ":
        return f"bj{code}"
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--take", type=int, default=0, help="只抓前 N 只（试跑）")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    ak = ensure_ak()
    OUT.mkdir(parents=True, exist_ok=True)

    idx = pd.read_parquet(ROOT / "data" / "instruments_index" / "instruments_index.parquet")
    idx = idx[["symbol", "name", "code"]].drop_duplicates("symbol").sort_values("symbol")
    if args.take:
        idx = idx.head(args.take)

    failed = []
    done = 0
    skipped = 0
    t0 = time.time()

    def fetch_one(row):
        sym = row.symbol
        part = OUT / f"symbol={sym}" / "part.parquet"
        if part.exists():
            try:
                if pd.read_parquet(part).shape[0] > 0:
                    return ("skip", sym, None)
            except Exception:
                pass
        ss = sina_symbol(sym)
        if not ss:
            return ("fail", sym, "no_market")
        for attempt in range(2):
            try:
                df = ak.index_zh_daily_sina(symbol=ss)
                if df is None or len(df) == 0:
                    return ("fail", sym, "empty")
                df = df.copy()
                df["date"] = pd.to_datetime(df["date"])
                df = df[df["date"] >= pd.Timestamp(START)]
                if len(df) < 100:
                    return ("fail", sym, f"short_{len(df)}")
                df["symbol"] = sym
                df["name"] = row.name
                part.parent.mkdir(parents=True, exist_ok=True)
                df[["symbol", "name", "date", "open", "high", "low", "close", "volume"]].to_parquet(
                    part, index=False
                )
                return ("ok", sym, None)
            except Exception as e:
                if attempt == 1:
                    return ("fail", sym, f"{type(e).__name__}:{str(e)[:60]}")
                time.sleep(0.6)
        return ("fail", sym, "unknown")

    rows = list(idx.itertuples(index=False))
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_one, r): r.symbol for r in rows}
        for i, fut in enumerate(as_completed(futs), 1):
            status, sym, reason = fut.result()
            if status == "ok":
                done += 1
            elif status == "skip":
                skipped += 1
            else:
                failed.append({"symbol": sym, "reason": reason})
            if i % 50 == 0:
                el = time.time() - t0
                print(f"[{i}/{len(rows)}] ok={done} skip={skipped} fail={len(failed)} "
                      f"{el:.0f}s", flush=True)

    FAILED.write_text(json.dumps(failed, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n完成：新增 {done}，跳过 {skipped}，失败 {len(failed)}，用时 {time.time()-t0:.0f}s")
    print(f"失败清单 {FAILED}")


if __name__ == "__main__":
    main()
