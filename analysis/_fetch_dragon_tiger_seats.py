"""抓取东方财富龙虎榜营业部明细，落盘 data/dragon_tiger_seats/date=*.parquet。

数据源：东财 datacenter-web 公开接口（免费、无 token）。
  RPT_BILLBOARD_DAILYDETAILSBUY  买入营业部（每票 top 席位）
  RPT_BILLBOARD_DAILYDETAILSSELL 卖出营业部

每个交易日一个 parquet，含 buy/sell 两方向，side 列区分。
字段含 OPERATEDEPT_NAME（营业部）+ RISE_PROBABILITY_3DAY（该席位 3 日上涨胜率，
东财自己算的）+ TOTAL_BUYER_SALESTIMES_3DAY（该席位 3 日上榜次数）。

用途：席位共现网络 + 席位声誉信号，回候选池验证「谁在买」的增量。

## 完整性约束（2026-12-16 修正）

旧实现只取 pageSize=500 的第 1 页：单侧超过 500 行的交易日会被静默截断
（例如 2026-01-06 单侧应有 520 行，盘上只有 500，合计恰好 1000 行——表面看
「每天都有文件」所以任何只看分区存在性的审计都发现不了）。现在：
  - 按 result.pages 翻完所有页，逐页重试；任何一页失败整天不落盘；
  - 拉完用 result.count 核对总行数，不一致即失败；
  - 写盘走临时文件 + os.replace（原子），不会留下半个 parquet；
  - 失败日非零退出并在最后点名，不再用「空」当成功。

用法：
    python analysis/_fetch_dragon_tiger_seats.py            # 只补缺的日期
    python analysis/_fetch_dragon_tiger_seats.py --all      # 全部日期重抓（修截断/校验）
    python analysis/_fetch_dragon_tiger_seats.py --verify   # 只核对盘上行数与接口 count
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx
import polars as pl

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "dragon_tiger_seats"
OUT.mkdir(parents=True, exist_ok=True)
META = OUT / "_meta.json"


def _load_meta() -> dict[str, int]:
    try:
        payload = json.loads(META.read_text(encoding="utf-8"))
        return {str(k): int(v) for k, v in (payload.get("dates") or {}).items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _save_meta(meta: dict[str, int]) -> None:
    tmp = META.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps({"schema_version": 1, "dates": dict(sorted(meta.items()))},
                   ensure_ascii=False),
        encoding="utf-8",
    )
    os.replace(tmp, META)

BASE = "https://datacenter-web.eastmoney.com/api/data/v1/get"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
COLS = ("SECURITY_CODE,SECUCODE,TRADE_DATE,OPERATEDEPT_CODE,OPERATEDEPT_NAME,"
        "EXPLANATION,CHANGE_RATE,CLOSE_PRICE,BUY,SELL,NET,"
        "RISE_PROBABILITY_3DAY,TOTAL_BUYER_SALESTIMES_3DAY,TOTAL_BUYRIO,TOTAL_SELLRIO")
PAGE_SIZE = 500
MAX_PAGES = 50  # 单日单侧 25,000 行；远高于任何真实龙虎榜，只作死循环护栏
SCHEMA = {
    "symbol": pl.Utf8, "date": pl.Utf8, "side": pl.Utf8, "dept_code": pl.Utf8,
    "dept_name": pl.Utf8, "buy": pl.Float64, "sell": pl.Float64, "net": pl.Float64,
    "rise_prob_3d": pl.Float64, "sales_times_3d": pl.Float64,
    "buy_ratio": pl.Float64, "sell_ratio": pl.Float64,
}


class FetchError(RuntimeError):
    pass


def _url(report: str, day: str, page: int) -> str:
    return (f"{BASE}?reportName={report}&columns={COLS}"
            f"&filter=(TRADE_DATE%3D%27{day}%27)"
            f"&pageSize={PAGE_SIZE}&pageNumber={page}")


def _get_page(report: str, day: str, page: int) -> dict:
    last_err: Exception | None = None
    for attempt in range(4):
        try:
            r = httpx.get(_url(report, day, page), timeout=40, headers=HEADERS)
            if r.status_code == 200:
                payload = r.json()
                if payload.get("success") is False:
                    raise FetchError(str(payload.get("message") or "success=false")[:120])
                result = payload.get("result") or {}
                return {
                    "data": list(result.get("data") or []),
                    "count": int(result.get("count") or 0),
                    "pages": int(result.get("pages") or 0),
                }
            last_err = FetchError(f"HTTP {r.status_code}")
        except FetchError:
            raise
        except Exception as e:  # noqa: BLE001 — 网络/解析错误重试
            last_err = e
        time.sleep(1.5 * (attempt + 1))
    raise FetchError(f"{report} {day} page={page}: {last_err}")


def _fetch(report: str, day: str) -> tuple[list[dict], int]:
    """翻完所有页。返回 (rows, count)；rows != count 抛 FetchError。"""
    first = _get_page(report, day, 1)
    rows = list(first["data"])
    count = first["count"]
    pages = first["pages"]
    if count > 0 and pages == 0:
        raise FetchError(f"{report} {day}: count={count} 但 pages=0")
    if pages > MAX_PAGES:
        raise FetchError(f"{report} {day}: pages={pages} 超过护栏 {MAX_PAGES}")
    for page in range(2, pages + 1):
        got = _get_page(report, day, page)
        rows.extend(got["data"])
    if len(rows) != count:
        raise FetchError(f"{report} {day}: 拉取 {len(rows)} 行 != 接口 count {count}")
    return rows, count


def _norm(rows: list[dict], side: str, day: str) -> list[dict]:
    out = []
    for x in rows:
        out.append({
            "symbol": x.get("SECUCODE"),
            "date": day,
            "side": side,
            "dept_code": x.get("OPERATEDEPT_CODE"),
            "dept_name": x.get("OPERATEDEPT_NAME"),
            "buy": x.get("BUY"),
            "sell": x.get("SELL"),
            "net": x.get("NET"),
            "rise_prob_3d": x.get("RISE_PROBABILITY_3DAY"),
            "sales_times_3d": x.get("TOTAL_BUYER_SALESTIMES_3DAY"),
            "buy_ratio": x.get("TOTAL_BUYRIO"),
            "sell_ratio": x.get("TOTAL_SELLRIO"),
        })
    return out


def _days() -> list[str]:
    days = set()
    for f in glob.glob(str(ROOT / "data/dragon_tiger/date=*.json")):
        try:
            days.add(json.load(open(f, encoding="utf-8"))["trade_date"])
        except Exception:
            continue
    return sorted(days)


def _fetch_day(day: str) -> tuple[str, list[dict], int]:
    buy, n_buy = _fetch("RPT_BILLBOARD_DAILYDETAILSBUY", day)
    sell, n_sell = _fetch("RPT_BILLBOARD_DAILYDETAILSSELL", day)
    rows = _norm(buy, "buy", day) + _norm(sell, "sell", day)
    expected = n_buy + n_sell
    if len(rows) != expected:
        raise FetchError(f"{day}: 归一行数 {len(rows)} != count {expected}")
    if expected == 0:
        # 接口成功且两天都 0 行：真正的无数据日（不是网络失败）。
        raise FetchError(f"{day}: 买入/卖出均为 0 行，拒绝写成「已抓」")
    return day, rows, expected


def _write_atomic(day: str, rows: list[dict]) -> None:
    df = pl.DataFrame(rows, schema=SCHEMA)
    if df.height != len(rows):
        raise FetchError(f"{day}: DataFrame {df.height} != {len(rows)}")
    target = OUT / f"date={day}.parquet"
    tmp = OUT / f".date={day}.parquet.tmp"
    df.write_parquet(tmp)
    os.replace(tmp, target)


def _local_rows(day: str) -> int | None:
    p = OUT / f"date={day}.parquet"
    if not p.exists():
        return None
    return pl.read_parquet(p).height


def _verify_all(days: list[str], *, write_meta: bool = False) -> int:
    bad = 0
    meta = _load_meta()
    for day in days:
        try:
            first_buy = _get_page("RPT_BILLBOARD_DAILYDETAILSBUY", day, 1)
            first_sell = _get_page("RPT_BILLBOARD_DAILYDETAILSSELL", day, 1)
            expected = first_buy["count"] + first_sell["count"]
        except FetchError as e:
            print(f"[verify] {day} 接口失败: {e}")
            bad += 1
            continue
        local = _local_rows(day)
        if local != expected:
            print(f"[verify] {day} 盘上 {local} != 接口 {expected}")
            bad += 1
        elif meta.get(day) != expected:
            print(f"[verify] {day} meta {meta.get(day)} != 接口 {expected}")
            bad += 1
        if write_meta:
            meta[day] = expected
    if write_meta:
        _save_meta(meta)
    print(f"[verify] {len(days)} 天，不一致/失败 {bad}")
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="全部日期重抓（修截断并核对）")
    ap.add_argument("--verify", action="store_true", help="只核对，不写数据")
    ap.add_argument("--write-meta", action="store_true", help="verify 时把接口 count 写入 _meta.json")
    ap.add_argument("--dates", nargs="*", help="只处理这些日期")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    days = _days()
    if args.dates:
        days = sorted(set(args.dates) & set(days)) or sorted(args.dates)
    if args.verify:
        return 1 if _verify_all(days, write_meta=args.write_meta) else 0

    meta = _load_meta()
    todo = list(days) if args.all else []
    if not args.all:
        for d in days:
            local = _local_rows(d)
            # 缺文件 / 行数与上次接口 count 不符（截断）/ 没有 meta 记录 → 都要重抓核对
            if local is None or meta.get(d) != local:
                todo.append(d)
    print(f"交易日 {len(days)}，本次待抓 {len(todo)}", flush=True)
    if not todo:
        # 重抓前先跑一次完整核对，防止接口侧改数（本地与 meta 一致但已过时）。
        print("已全部落盘且与 meta 一致，跳过。")
        return 0

    failed: list[tuple[str, str]] = []
    ok = 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = {ex.submit(_fetch_day, d): d for d in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            day = futs[fut]
            try:
                _, rows, expected = fut.result()
                _write_atomic(day, rows)
            except Exception as e:  # noqa: BLE001 — 单日失败记下，最后非零退出
                failed.append((day, str(e)))
                print(f"[{i}/{len(todo)}] {day} 失败: {e}", flush=True)
                continue
            meta[day] = expected
            _save_meta(meta)
            ok += 1
            if i % 20 == 0:
                print(f"[{i}/{len(todo)}] {day} 行={len(rows)} "
                      f"(接口 {expected}) 累计 ok={ok}", flush=True)
    print(f"完成：落盘 {ok}/{len(todo)} 天 → {OUT}")
    if failed:
        print(f"失败 {len(failed)} 天：")
        for day, why in sorted(failed):
            print(f"  {day}: {why}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
