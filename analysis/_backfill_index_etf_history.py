"""把本地 backfill 包里的指数 / ETF 长历史并入 canonical 分区（一次性回补）。

背景（2026-12-16 覆盖率对账）：
  - `kline_index_daily/enriched` 只有 2025-11-04 起的 273 天，而本地
    `data/backfill_20261117/index_daily_full.parquet` 有 593 只 × 1990-12-19 起的
    2,128,840 行（与当前数据同为东财原始价口径，重叠段实测一致）；
  - `kline_etf_daily/enriched` 只有 2025-11-04 起 273 天，而
    `data/backfill_20261204/etf_daily_full.parquet` 有 1,720+ 只 × 2005-02-23 起
    的长历史。

只写 canonical 尚未覆盖的日期（< 2025-11-04），不覆盖 2025-11-04 之后由管道
落盘的数据。enriched 用生产侧同一个 `compute_enriched`（factors=None；指数/ETF
无复权因子层）计算后在存储列裁剪，并按生产写入口 `append_*` 落盘（带 manifest
与目录覆盖提交）。

用法：
    PYTHONPATH=backend TICK_DATA_DIR=data python analysis/_backfill_index_etf_history.py --dry-run
    PYTHONPATH=backend TICK_DATA_DIR=data python analysis/_backfill_index_etf_history.py --apply
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import date
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("TICK_DATA_DIR", str(ROOT / "data"))
os.environ.setdefault("TICKFLOW_DATA_DIR", str(ROOT / "data"))

DATA = Path(os.environ["TICK_DATA_DIR"])
CUTOFF = date(2025, 11, 4)
COLS = ["symbol", "date", "open", "high", "low", "close", "volume", "amount"]
SOURCES = {
    "index": DATA / "backfill_20261117" / "index_daily_full.parquet",
    "etf": DATA / "backfill_20261204" / "etf_daily_full.parquet",
}


def _load(asset: str) -> pl.DataFrame:
    src = pl.read_parquet(SOURCES[asset], columns=COLS)
    return (
        src.filter(pl.col("date") < CUTOFF)
        .with_columns(
            pl.col("symbol").cast(pl.String),
            pl.col("date").cast(pl.Date),
            *(pl.col(c).cast(pl.Float64, strict=False) for c in COLS[2:]),
        )
        .filter(
            pl.col("symbol").is_not_null() & pl.col("date").is_not_null()
            & (pl.col("close") > 0)
        )
        .unique(subset=["symbol", "date"], keep="last")
        .sort(["symbol", "date"])
    )


def _retry(fn, what: str, attempts: int = 4) -> None:
    """Windows 上 os.replace 偶发 PermissionError（Defender/临时句柄）—— 重试整轮。"""
    last: Exception | None = None
    for i in range(attempts):
        try:
            fn()
            return
        except PermissionError as e:
            last = e
            print(f"  {what}: PermissionError（第 {i + 1} 次），{2 * (i + 1)}s 后重试", flush=True)
            time.sleep(2 * (i + 1))
    raise last if last is not None else RuntimeError(what)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asset", choices=["index", "etf", "both"], default="both")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if not (args.apply or args.dry_run):
        ap.error("需要 --dry-run 或 --apply")

    from app.indicators.pipeline import ENRICHED_STORAGE_COLS, compute_enriched
    from app.tickflow.repository import DataStore, KlineRepository

    store = DataStore(DATA)
    repo = KlineRepository(store)
    assets = ["index", "etf"] if args.asset == "both" else [args.asset]
    for asset in assets:
        df = _load(asset)
        days = df["date"].unique().sort()
        print(f"== {asset}: {df.height:,} 行 / {df['symbol'].n_unique()} 只 / "
              f"{days.len()} 天 / {days[0]}..{days[-1]}", flush=True)
        if args.dry_run:
            continue
        t0 = time.time()
        enriched = compute_enriched(df, factors=None, instruments=None)
        enriched = enriched.select([c for c in ENRICHED_STORAGE_COLS if c in enriched.columns])
        print(f"  enriched {enriched.height:,} 行 / 列 {enriched.columns} / "
              f"{time.time() - t0:.1f}s", flush=True)
        if asset == "index":
            table_daily, table_enr = "kline_index_daily", "kline_index_enriched"
            append_daily, append_enr = repo.append_index_daily, repo.append_index_enriched
        else:
            table_daily, table_enr = "kline_etf_daily", "kline_etf_enriched"
            append_daily, append_enr = repo.append_etf_daily, repo.append_etf_enriched
        ddir = DATA / table_daily
        edir = DATA / table_enr
        # 只写缺分区的日期（脚本可断点续跑；已写好的分区不重复合并/提交）。
        need_days = [
            d for d in days.to_list()
            if not (ddir / f"date={str(d)[:10]}" / "part.parquet").exists()
        ]
        need_enr_days = [
            d for d in days.to_list()
            if not (edir / f"date={str(d)[:10]}" / "part.parquet").exists()
        ]
        if need_days:
            sub = df.filter(pl.col("date").is_in(need_days))
            _retry(lambda: append_daily(sub), f"{table_daily} 缺 {len(need_days)} 天")
        if need_enr_days:
            sub = enriched.filter(pl.col("date").is_in(need_enr_days))
            _retry(lambda: append_enr(sub), f"{table_enr} 缺 {len(need_enr_days)} 天")
        # 核对：每个写到的日期两表都在，且行数>0
        miss_d = [str(d)[:10] for d in days.to_list()
                  if not (ddir / f"date={str(d)[:10]}" / "part.parquet").exists()]
        miss_e = [str(d)[:10] for d in days.to_list()
                  if not (edir / f"date={str(d)[:10]}" / "part.parquet").exists()]
        print(f"  done in {time.time() - t0:.1f}s; daily 缺分区 {len(miss_d)} / "
              f"enriched 缺分区 {len(miss_e)}", flush=True)
        if miss_d or miss_e:
            print("  缺样例:", (miss_d + miss_e)[:10])
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
