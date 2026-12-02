"""kline_5min 补尾的命令行入口（--check / --fill / --verify）。

核心逻辑在 `app.services.five_min_fill`（reconciler 与脚本共用同一份定义）。本文件只做
参数解析与打印，以及 `--check` 的「派生 vs 盘上 tdx 5min」逐 bar 对账（一次性验证工具）。

用法（仓库根目录，宿主 venv，纯本地计算，不需要 tdxrs）：

    backend/.venv/Scripts/python.exe analysis/_fill_5min_from_1min.py --check 2026-11-30
    backend/.venv/Scripts/python.exe analysis/_fill_5min_from_1min.py --fill
    backend/.venv/Scripts/python.exe analysis/_fill_5min_from_1min.py --fill --dates 2026-12-01
    backend/.venv/Scripts/python.exe analysis/_fill_5min_from_1min.py --verify

`--check` 是写入前置闸门：1min 派生 5min vs 盘上 tdx 5min，结构不一致或超容差即退出 1。
容差照 `_fill_1560 --check`（复权标定末位）。
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("TICK_DATA_DIR", str(ROOT / "data"))

from app.services.five_min_fill import (  # noqa: E402
    COLS,
    fill_day,
    load_1min,
    missing_symbols,
    resample_1m,
    validate_raw,
)

DATA = Path(os.environ["TICK_DATA_DIR"])
OUT = DATA / "kline_5min"


def _days(table: Path) -> list[str]:
    return sorted(p.name[5:] for p in table.iterdir() if p.name.startswith("date="))


def cmd_check(day: str) -> int:
    """对账闸门：1min 派生 5min vs 盘上 tdx 5min，结构 + 容差（照 _fill_1560）。"""
    df1 = load_1min(DATA, day)
    if df1.is_empty():
        print(f"[check] {day} 无 1min 数据")
        return 1
    mine = resample_1m(df1)
    drift = validate_raw(mine, DATA, day)
    if drift:
        print(f"[check] !! 末根 close 偏离日线 raw_close 超容差：{drift[:10]}")
    stored_path = OUT / f"date={day}" / "part.parquet"
    if not stored_path.exists():
        print(f"[check] {day} 盘上无 5min，无法对账")
        return 1
    stored = pl.read_parquet(stored_path)
    keys_mine = mine.select(["symbol", "datetime"])
    keys_old = stored.select(["symbol", "datetime"])
    only_mine = keys_mine.join(keys_old, on=["symbol", "datetime"], how="anti").height
    only_old = keys_old.join(keys_mine, on=["symbol", "datetime"], how="anti").height
    d = mine.join(stored, on=["symbol", "datetime"], how="inner", suffix="_old")
    tol = {"open": 5e-3, "high": 5e-3, "low": 5e-3, "close": 5e-3,
           "volume": 5.0, "amount": 1e4}
    worst = {c: float((d[c] - d[f"{c}_old"]).abs().max() or 0.0)
             for c in ("open", "high", "low", "close", "volume", "amount")}
    diff_bars = d.filter((pl.col("close") - pl.col("close_old")).abs() > 0).height
    over = {c: v for c, v in worst.items() if v > tol[c]}
    # 覆盖差异不判失败：only_mine = 1min 有而盘上缺（掉队/新上市，正是要补的）；
    # only_old = 盘上有而 1min 反而没有（1min 数据问题，不可用派生覆盖，才拒绝）。
    ok = not over and only_old == 0
    print(f"[check] {day}  派生 {mine.height:,} 行/{mine['symbol'].n_unique()} 只 "
          f"vs 盘上 {stored.height:,} 行/{stored['symbol'].n_unique()} 只；"
          f"仅我有 {only_mine}（盘上缺/待补）/ 仅盘上有 {only_old}；"
          f"共有行 {d.height:,}，有差 {diff_bars:,} 根；"
          f"max|Δ| = " + ", ".join(f"{c} {v:.3e}" for c, v in worst.items())
          + ("" if ok else f"  >>> 超容差: {over}"))
    print("⇒ 同源同构造，可以续写" if ok else "!! 数值超容差或 1min 反而缺股：拒绝写入，先查口径")
    return 0 if ok else 1


def cmd_fill(dates: list[str] | None, since: str | None) -> int:
    today = date.today().isoformat()
    src_days = _days(DATA / "kline_minute")
    all_days = [d for d in src_days if d < today]  # 排除盘中今日，5min 是盘后定版产物
    if since:
        all_days = [d for d in all_days if d >= since]
    todo = dates or all_days
    if not todo:
        print("[fill] 无待补日")
        return 0
    total = 0
    for day in todo:
        missing = missing_symbols(DATA, day)
        if not missing:
            continue
        print(f"[fill] {day} 缺 {len(missing)} 只: "
              f"{missing[:12]}{'…' if len(missing) > 12 else ''}", flush=True)
        total += fill_day(DATA, day, missing)
    print(f"[fill] done 共补 {total:,} 行")
    return 0


def cmd_verify(since: str | None) -> int:
    """补后断言：每个 1min 覆盖日（< 今日），5min 的有成交 symbol 集 ⊇ 1min 的。"""
    today = date.today().isoformat()
    days = [d for d in _days(DATA / "kline_minute") if d < today]
    if since:
        days = [d for d in days if d >= since]
    bad = 0
    for day in days:
        missing = missing_symbols(DATA, day)
        if missing:
            bad += 1
            print(f"[verify] !! {day} 仍缺 {len(missing)} 只: {missing[:12]}")
    print(f"[verify] 检查 {len(days)} 天，"
          + ("全部 5min ⊇ 1min" if not bad else f"{bad} 天仍有缺口"))
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check")
    ap.add_argument("--fill", action="store_true")
    ap.add_argument("--dates")
    ap.add_argument("--since")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args()
    if a.check:
        return cmd_check(a.check)
    if a.verify:
        return cmd_verify(a.since)
    if a.fill:
        days = [d.strip() for d in a.dates.split(",")] if a.dates else None
        return cmd_fill(days, a.since)
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
