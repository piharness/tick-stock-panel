"""ETF IOPV 实时序列采集器（东方财富 f441 字段）。

原理：东财 ETF 列表接口的 f441 = IOPV 实时估值，f2 = 最新价，
     溢价率 = f2 / f441 - 1。

用法：
    python analysis/_fetch_etf_iopv.py --pages 3 --once          # 采一轮
    python analysis/_fetch_etf_iopv.py --pages 3 --interval 15   # 守护，15 秒一轮
    python analysis/_fetch_etf_iopv.py --pages 17 --interval 30  # 全市场

输出：data/etf_iopv/iopv_YYYYMMDD.jsonl（append-only，每行一条快照）

注意：
- 按 f6（成交额）降序取页，前 3 页 ≈ 300 只，覆盖绝大部分套利机会
- 东财有频率限制，interval 不要低于 5 秒；被限流会返回 rc != 0
- 货币 ETF（511880/511990 等）无 IOPV，f441 为 "-"，跳过
- f441 是"实时估值"，实际刷新频率未知，做折溢价监控够用；
  要做毫秒级套利需 QMT 的 hfiopv（100ms，含申购/赎回两侧）
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "etf_iopv"
BASE = "https://push2.eastmoney.com/api/qt/clist/get"
FS = "b:MK0021,b:MK0022,b:MK0023,b:MK0024"
UT = "bd1d9ddb04089700cf9c27f6f7426281"
HDR = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}


def fetch_page(pn: int, pz: int = 100) -> list[dict]:
    url = (
        f"{BASE}?pn={pn}&pz={pz}&po=1&np=1&ut={UT}&fltt=2&invt=2"
        f"&fid=f6&fs={FS}&fields=f2,f6,f12,f14,f441"
    )
    raw = urllib.request.urlopen(urllib.request.Request(url, headers=HDR), timeout=10).read()
    obj = json.loads(raw)
    if obj.get("rc") != 0 or not obj.get("data"):
        raise RuntimeError(f"eastmoney rc={obj.get('rc')} page={pn}")
    return obj["data"].get("diff") or []


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def snapshot(pages: int) -> list[dict]:
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for pn in range(1, pages + 1):
        try:
            diff = fetch_page(pn)
        except Exception as e:  # noqa: BLE001
            print(f"  page {pn} fail: {e}", flush=True)
            break
        if not diff:
            break
        for d in diff:
            px, iv, amt = f(d.get("f2")), f(d.get("f441")), f(d.get("f6"))
            if px is None or iv is None or iv <= 0 or px <= 0:
                continue
            rows.append({
                "ts": ts,
                "code": d.get("f12"),
                "name": d.get("f14"),
                "price": px,
                "iopv": iv,
                "amount": amt,
                "premium_bp": round((px / iv - 1.0) * 1e4, 2),
            })
        time.sleep(0.3)
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=3, help="按成交额降序取前 N 页（100/页）")
    ap.add_argument("--interval", type=float, default=15.0, help="轮询间隔秒")
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    n = 0
    while True:
        rows = snapshot(args.pages)
        if rows:
            path = OUT / f"iopv_{dt.date.today():%Y%m%d}.jsonl"
            with path.open("a", encoding="utf-8") as fh:
                for r in rows:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            n += len(rows)
            top = sorted(rows, key=lambda r: abs(r["premium_bp"]), reverse=True)[:3]
            tag = "  ".join(f"{r['code']}{r['premium_bp']:+.0f}bp" for r in top)
            print(f"[{rows[0]['ts'][11:]}] {len(rows)} 只 累计 {n} 条  偏离最大: {tag}", flush=True)
        if args.once:
            break
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
