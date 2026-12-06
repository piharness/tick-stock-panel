"""可转债全集：东财转债列表 → 债券代码/正股代码/上市时间/规模/评级。

正股代码映射为仓库统一 symbol（6xxxxx→.SH、0/3xxxxx→.SZ、4/8xxxxx→.BJ）。
产出 data/cb/universe.parquet（code, name, stock_code, stock_symbol, list_date, scale, rating, conv_price_now）。
用法：backend/.venv/Scripts/python.exe analysis/_cb_build_universe.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analysis"))
VENDOR = Path("D:/DSH/_vendor_ak")
if str(VENDOR) not in sys.path:
    sys.path.append(str(VENDOR))

import akshare as ak  # noqa: E402

OUT_DIR = ROOT / "data" / "cb"
OUT = OUT_DIR / "universe.parquet"


def to_symbol(code: str) -> str | None:
    c = str(code).zfill(6)
    if c.startswith("6"):
        return f"{c}.SH"
    if c.startswith(("0", "3")):
        return f"{c}.SZ"
    if c.startswith(("4", "8")):
        return f"{c}.BJ"
    return None


def main() -> None:
    raw = ak.bond_cb_list_em()
    df = pd.DataFrame({
        "code": raw["债券代码"].astype(str).str.zfill(6),
        "name": raw["债券简称"],
        "stock_code": raw["正股代码"].astype(str).str.zfill(6),
        "stock_symbol": raw["正股代码"].astype(str).str.zfill(6).map(to_symbol),
        "list_date": pd.to_datetime(raw["上市时间"], errors="coerce"),
        "scale": pd.to_numeric(raw["发行规模"], errors="coerce"),
        "rating": raw["信用评级"],
        "conv_price_now": pd.to_numeric(raw["转股价"], errors="coerce"),
    })
    df = df.drop_duplicates("code").sort_values("code").reset_index(drop=True)
    listed = df["list_date"].notna()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    df.to_parquet(OUT, index=False)
    print(f"全集 {len(df)} 只（已上市 {listed.sum()} / 待上市 {(~listed).sum()}）")
    print(f"  正股 symbol 缺失 {df['stock_symbol'].isna().sum()} 只")
    print(f"  → {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
