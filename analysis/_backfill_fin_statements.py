"""把 backfill 包的财务三表历史期补进 canonical `data/financials/{table}/part.parquet`。

canonical 三表只有 11–16 个报告期（2022 起，约 44,635 行/表）；本地
`data/backfill_20261117/fin_{balance,income,cashflow}.parquet` 有 109-139 期
（1988/1989/1996 起）。两套口径不同的列保留原样（union_by_name 读取可兼容）：
  - 共有列按名字对齐；
  - canonical 独有列（如 total_current_assets / fiscal_year）历史行为 null；
  - backfill 独有列（accounts_payable / inventory / fixed_asset / current_ratio…）
    只出现在历史行；
  - **同一 (symbol, period_end) 以 canonical 为准**，只补 canonical 没有的期。
写前备份 part.parquet.bak-20261216（同目录、*.parquet 之外的扩展名，不被 glob 读入）。
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("TICK_DATA_DIR", str(ROOT / "data"))
DATA = Path(os.environ["TICK_DATA_DIR"])
TABLES = {
    "balance_sheet": "fin_balance.parquet",
    "income": "fin_income.parquet",
    "cash_flow": "fin_cashflow.parquet",
}


def merge_table(table: str, src_name: str) -> pl.DataFrame:
    canon_path = DATA / "financials" / table / "part.parquet"
    canon = pl.read_parquet(canon_path)
    raw = pl.read_parquet(DATA / "backfill_20261117" / src_name)
    raw = raw.drop([c for c in ("end_date",) if c in raw.columns])
    for c in ("period_end", "announce_date"):
        if c in raw.columns:
            raw = raw.with_columns(pl.col(c).cast(pl.Date).cast(pl.String))
    # canonical 缺的列补 null（保持 canonical dtype / 列顺序在前）
    for col, dtype in canon.schema.items():
        if col not in raw.columns:
            raw = raw.with_columns(pl.lit(None, dtype=dtype).alias(col))
    add = raw.join(
        canon.select(["symbol", "period_end"]).unique(),
        on=["symbol", "period_end"], how="anti",
    )
    merged = pl.concat([canon, add], how="diagonal_relaxed").sort(["symbol", "period_end"])
    dup = merged.group_by(["symbol", "period_end"]).len().filter(pl.col("len") > 1)
    if dup.height:
        raise RuntimeError(f"{table}: 合并后 (symbol, period_end) 仍有重复 {dup.height} 组")
    return merged


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    out: dict[str, pl.DataFrame] = {}
    for table, src in TABLES.items():
        merged = merge_table(table, src)
        out[table] = merged
        canon = pl.read_parquet(DATA / "financials" / table / "part.parquet")
        print(f"{table}: 行 {canon.height:,} -> {merged.height:,}；"
              f"期数 {canon['period_end'].n_unique()} -> {merged['period_end'].n_unique()}；"
              f"列 {canon.width} -> {merged.width}")
    if not args.apply:
        print("[dry-run] 未写盘")
        return 0
    for table, merged in out.items():
        path = DATA / "financials" / table / "part.parquet"
        bak = path.with_name(path.name + ".bak-20261216")
        if not bak.exists():
            shutil.copy2(path, bak)
        tmp = path.with_name(path.name + ".tmp")
        merged.write_parquet(tmp)
        os.replace(tmp, path)
    print("written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
