"""同花顺涨停池回填/增量 —— 全量涨停原因（含首封、开板、板型、封单）。

为什么必须每天拉：接口只保留**近一年**（2025-11-28 可取、2025-11-03 报参数不合法），
窗口外永久不可补。龙虎榜 provider 也是同样的限制，两份数据都靠每天落盘续命。

用法（仓库根目录，宿主 venv）：

    # 体检：本地覆盖了多少交易日、每天多少行/多少原因
    backend/.venv/Scripts/python.exe analysis/_backfill_limit_up_pool.py --check

    # 回填最近 370 天里缺的日子（已在的跳过）
    backend/.venv/Scripts/python.exe analysis/_backfill_limit_up_pool.py

    # 只补今天 / 指定区间
    backend/.venv/Scripts/python.exe analysis/_backfill_limit_up_pool.py --start 2026-12-04 --end 2026-12-04

    # 重拉（覆盖已有文件）
    backend/.venv/Scripts/python.exe analysis/_backfill_limit_up_pool.py --force --start 2026-11-20

退出码：0 正常；1 有失败日（网络/接口错误，可重跑，已写的不会重拉）。
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("TICK_DATA_DIR", str(ROOT / "data"))

from app.services import limit_up_pool as pool  # noqa: E402
from app.services.trading_days import kline_trading_days  # noqa: E402

DATA = Path(os.environ["TICK_DATA_DIR"])


def _calendar() -> list[date]:
    return kline_trading_days(DATA)


def check() -> int:
    days = pool.days_available(DATA)
    if not days:
        print("没有 limit_up_pool 数据；先跑一次回填。")
        return 1
    import polars as pl

    total = 0
    reasons = 0
    empty = []
    for d in days:
        f = pool.day_path(DATA, d)
        try:
            df = pl.read_parquet(f)
        except Exception as e:  # noqa: BLE001
            print(f"  {d} 读取失败: {e}")
            continue
        n = df.height
        r = int(df.filter(pl.col("reason").is_not_null()).height)
        total += n
        reasons += r
        if n == 0:
            empty.append(d)
    cal = _calendar()
    in_range = [d for d in cal if days[0] <= d <= days[-1]]
    missing = sorted(set(in_range) - set(days))
    print(f"覆盖 {depths(days)}")
    print(f"区间内交易日 {len(in_range)}，缺 {len(missing)} 天{('：' + ', '.join(map(str, missing[:10]))) if missing else ''}")
    print(f"行数 {total}，有原因 {reasons}（{reasons / max(total, 1):.1%}），空表 {len(empty)} 天")
    return 0 if not missing else 1


def depths(days: list[date]) -> str:
    return f"{days[0]} → {days[-1]}（{len(days)} 天）"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只体检，不抓取")
    ap.add_argument("--start", type=date.fromisoformat, default=None)
    ap.add_argument("--end", type=date.fromisoformat, default=None)
    ap.add_argument("--days", type=int, default=370, help="默认回填窗口（自然日）")
    ap.add_argument("--force", action="store_true", help="覆盖已存在的文件")
    ap.add_argument("--sleep", type=float, default=1.0, help="每个交易日之间的间隔秒数")
    args = ap.parse_args()

    if args.check:
        return check()

    cal = _calendar()
    if not cal:
        print("没有交易日历（kline_daily 为空）")
        return 1
    end = args.end or date.today()
    start = args.start or (end - timedelta(days=args.days))
    targets = [d for d in cal if start <= d <= end]
    todo = [d for d in targets if args.force or not pool.has_day(DATA, d)]
    print(f"目标区间 {start} → {end}：{len(targets)} 个交易日，待拉 {len(todo)} 天")

    written = 0
    rows_total = 0
    failures: list[date] = []
    consecutive_invalid = 0
    for i, d in enumerate(todo, 1):
        try:
            rows = pool.fetch_day(d)
        except pool.PoolError as e:
            if e.date_invalid:
                consecutive_invalid += 1
                print(f"  {d} 超出接口一年窗口（{consecutive_invalid} 连）")
                # 只有「已经成功拉到过」之后连续 8 天不可取，才说明走到了窗口边界；
                # 区间起点在窗口外时，前面几天必然不可取，跳过继续。
                if written > 0 and consecutive_invalid >= 8:
                    print("连续 8 天不可取 —— 已到窗口边界，停止。")
                    break
                continue
            consecutive_invalid = 0
            failures.append(d)
            print(f"  {d} 失败: {e}")
            continue
        consecutive_invalid = 0
        pool.write_day(DATA, d, rows)
        written += 1
        rows_total += len(rows)
        if i % 20 == 0 or i == len(todo):
            print(f"  [{i}/{len(todo)}] {d} 写入 {len(rows)} 行（累计 {rows_total}）")
        sys.stdout.flush()
        if args.sleep:
            import time

            time.sleep(args.sleep)

    print(f"完成：写入 {written} 天 / {rows_total} 行；失败 {len(failures)} 天")
    if failures:
        print("失败日（可重跑，已写的会跳过）：", ", ".join(map(str, failures[:20])))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
