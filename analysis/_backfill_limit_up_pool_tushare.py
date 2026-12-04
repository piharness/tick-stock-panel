"""Tushare 历史涨停原因回填 —— 补 2025-11-19 之前的缺口。

同花顺直连接口只给**近一年**（2025-11-19 起），窗口外永久不可补。Tushare 的
`limit_list_ths` 转发同一份同花顺涨跌停榜单（字段 `lu_desc` 就是涨停原因），
历史**从 2023-11-01 起**、单次 4000 条、支持按 `trade_date` 或区间查询。

两者是同一份数据，所以写进**同一个** `data/limit_up_pool/date=*.parquet`，
只在 `source` 列标注来源（ths / tushare）；下游（页面、家族词典）不区分。

门槛：该接口需 **8000 积分**（Tushare 500 元档 = 5000 积分，8000 需更高档或
单独开通）。没有 token 时脚本会直接退出并说明，不会静默跳过。

用法（仓库根目录，宿主 venv）：

    # 体检（覆盖范围/缺日/按源/首封缺失/封单量级）
    backend/.venv/Scripts/python.exe analysis/_backfill_limit_up_pool_tushare.py --check

    # 只补本地缺的日子，默认 2023-11-01 → 本地最早一天的前一天
    backend/.venv/Scripts/python.exe analysis/_backfill_limit_up_pool_tushare.py

    # 指定区间 / 覆盖已有
    backend/.venv/Scripts/python.exe analysis/_backfill_limit_up_pool_tushare.py --start 2024-01-01 --end 2024-06-30 --force

凭证：环境变量 TUSHARE_TOKEN，或 data/user_data/secrets.json 的 tushare_token。

退出码：0 正常；1 有失败日（可重跑）；2 凭证/权限问题（重跑无用）。
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("TICK_DATA_DIR", str(ROOT / "data"))

from app.services import limit_up_pool as pool
from app.services import tushare_client
from app.services.trading_days import kline_trading_days

DATA = Path(os.environ["TICK_DATA_DIR"])

#: Tushare `limit_list_ths` 的历史起点（文档写死）。
TUSHARE_START = date(2023, 11, 1)


def print_audit() -> int:
    a = pool.audit(DATA)
    if not a.get("days"):
        print("没有 limit_up_pool 数据；先跑一次回填。")
        return 1
    seal = a["seal_median"]
    print(f"覆盖 {a['first']} → {a['last']}（{a['days']} 天）")
    print(f"行数 {a['rows']}，有原因 {a['reasons']}（{a['reason_rate']:.1%}），空表 {a['empty_days']} 天")
    print(f"区间内交易日 {a['calendar_days']}，缺 {len(a['missing'])} 天"
          + (f"：{', '.join(a['missing'][:10])}" if a["missing"] else ""))
    if a["by_source"]:
        print("按来源：" + "，".join(f"{k} {v} 行" for k, v in sorted(a["by_source"].items())))
    if seal:
        # 封单额中位数是单位哨兵：同花顺给「元」，若某源给「手」会掉两个数量级
        print(f"封单额中位 {seal / 1e4:.0f} 万（缺 {a['no_seal']} 行）")
    return 0 if not a["missing"] else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只体检，不抓取")
    ap.add_argument("--start", type=date.fromisoformat, default=None)
    ap.add_argument("--end", type=date.fromisoformat, default=None)
    ap.add_argument("--force", action="store_true", help="覆盖已存在的文件")
    ap.add_argument("--sleep", type=float, default=0.35, help="每个交易日之间的间隔秒数")
    args = ap.parse_args()

    if args.check:
        return print_audit()

    token = tushare_client.resolve_token(DATA)
    if not token:
        print("缺少 Tushare token。二选一：")
        print("  1) 环境变量 TUSHARE_TOKEN=xxxx")
        print(f"  2) {DATA / 'user_data' / 'secrets.json'} 写入 \"tushare_token\": \"xxxx\"")
        print("该接口需 8000 积分（见 https://tushare.pro/document/2?doc_id=355）")
        return 2

    cal = kline_trading_days(DATA)
    if not cal:
        print("没有交易日历（kline_daily 为空）")
        return 1

    existing = pool.days_available(DATA)
    # 默认只补「本地最早一天之前」的那段：已有的日子是同花顺直连的一手数据，
    # 不该被转发版覆盖（force 时才覆盖）。
    default_end = (existing[0] - timedelta(days=1)) if existing else date.today()
    start = args.start or TUSHARE_START
    end = args.end or default_end
    if end < start:
        print(f"本地已覆盖到 {existing[0] if existing else '—'}，没有需要补的日子。")
        return 0

    targets = [d for d in cal if start <= d <= end]
    todo = [d for d in targets if args.force or not pool.has_day(DATA, d)]
    print(f"目标区间 {start} → {end}：{len(targets)} 个交易日，待拉 {len(todo)} 天")
    if not todo:
        return 0

    written = rows_total = 0
    failures: list[date] = []
    t0 = time.time()
    for i, d in enumerate(todo, 1):
        try:
            rows = pool.fetch_day_tushare(d, token=token)
        except tushare_client.TushareError as e:
            if e.no_token or e.no_permission:
                print(f"\n停止：{e}")
                if e.no_permission:
                    print("该接口需 8000 积分；当前 token 积分不足或无该接口权限。")
                return 2
            if e.rate_limited:
                print(f"  {d} 频率超限，等待 60s 重试")
                time.sleep(60)
                try:
                    rows = pool.fetch_day_tushare(d, token=token)
                except tushare_client.TushareError as retry_error:
                    failures.append(d)
                    print(f"  {d} 重试仍失败: {retry_error}")
                    continue
            else:
                failures.append(d)
                print(f"  {d} 失败: {e}")
                continue
        # 空列表 = 非交易日或当日无涨停；仍落盘，避免下次重复探测
        pool.write_day(DATA, d, rows, source="tushare")
        written += 1
        rows_total += len(rows)
        if i % 20 == 0 or i == len(todo):
            rate = i / max(time.time() - t0, 1e-6)
            print(f"  [{i}/{len(todo)}] {d} 写入 {len(rows)} 行"
                  f"（累计 {rows_total}，{rate:.1f} 天/s）")
        sys.stdout.flush()
        if args.sleep:
            time.sleep(args.sleep)

    print(f"完成：写入 {written} 天 / {rows_total} 行；失败 {len(failures)} 天")
    if failures:
        print("失败日（可重跑，已写的会跳过）：", ", ".join(map(str, failures[:20])))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
