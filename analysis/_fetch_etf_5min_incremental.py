"""增量回补 ETF 5min（新浪），保留历史、只 append 新交易日。

为什么不能直接重跑 `fetch_5min_sina.py`：那是「tick 制度负控」的全量重拉——
`datalen=1023` 只返回最近 21 个交易日，`write_parquet` 是覆盖写，且 `_done.json`
是 symbol 级 checkpoint（标的一旦在列表里就永不再拉）。直接重跑会把现有 162 天
历史（2026-03-25 起）截成 21 天，还会因 checkpoint 全命中而什么都不拉。

本脚本：对现有 parquet 的 universe 每只拉最近 1023 根，只取「大于现有最大日期」
的 bar，与旧 parquet union 去重后原子写回 —— 历史不动，只补缺的交易日。

用法：
    backend/.venv/Scripts/python.exe analysis/_fetch_etf_5min_incremental.py [workers]
"""
from __future__ import annotations

import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
P = DATA / "etf_5min_sina" / "etf_5min.parquet"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_5min_sina as f5  # noqa: E402


def main() -> None:
    workers = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    old = pl.read_parquet(P).sort(["symbol", "datetime"])
    max_date = old["date"].max()
    syms = sorted(old["symbol"].unique().to_list())
    print(f"现有 {old.height:,} 行 / {len(syms)} 只，max_date={max_date}", flush=True)

    new_frames: list[dict] = []
    bad: list[str] = []
    t0 = time.time()
    with httpx.Client(limits=httpx.Limits(max_connections=workers + 6)) as client:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(f5.fetch_one, client, s): s for s in syms}
            for i, fu in enumerate(as_completed(futs), 1):
                sym, res = fu.result()
                if isinstance(res, str):
                    bad.append(sym)
                elif res:
                    for o in res:
                        d = o["datetime"][:10]
                        if d > str(max_date):
                            o["date"] = d
                            new_frames.append(o)
                if i % 200 == 0 or i == len(syms):
                    print(f"  {i}/{len(syms)}  新增 {len(new_frames):,} 失败 {len(bad)} "
                          f"{time.time() - t0:.0f}s", flush=True)

    if bad:
        print(f"失败 {len(bad)} 只（保留旧数据）", flush=True)

    if not new_frames:
        print("没有新交易日，无需写回", flush=True)
        return

    new = (pl.DataFrame(new_frames)
           .with_columns(pl.col("datetime").str.strptime(pl.Datetime, "%Y-%m-%d %H:%M:%S"))
           .with_columns(pl.col("datetime").dt.date().alias("date"))
           .select(old.columns))
    merged = (pl.concat([old, new])
              .unique(subset=["symbol", "datetime"], keep="last")
              .sort(["symbol", "datetime"]))
    tmp = P.with_suffix(".parquet.tmp")
    merged.write_parquet(tmp)
    tmp.replace(P)
    print(f"写回 {P.name}：{merged.height:,} 行，max_date={merged['date'].max()}，"
          f"新增 {merged['date'].max()} 之后 {new['date'].n_unique()} 个交易日", flush=True)


if __name__ == "__main__":
    main()
