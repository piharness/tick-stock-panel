"""抓取 ETF 管理费 + 托管费，缓存到 data/etf_lifecycle/fees.json。

用途：/lifecycle#carriers 的「同主题选哪只壳」成本表。
  - 数据源：天天基金基金概况（`fundf10.eastmoney.com/jbgk_{code}.html`），
    与 etf_watch_dividend.py 同源；只抓静态费率，不参与日频管道。
  - 口径：`fee_rate` = 管理费率 + 托管费率（年化小数，如 0.20% → 0.002）。
    页面显示为百分比；管理/托管任一缺失则不臆造，保留 null。
  - 缓存：只对缓存里没有的标的发起请求；`--refresh` 全量重抓。

运行：
    backend/.venv/Scripts/python.exe analysis/_fetch_etf_fees.py
"""
from __future__ import annotations

import argparse
import json
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = DATA / "etf_lifecycle" / "fees.json"
LATEST = DATA / "etf_lifecycle" / "latest.json"
URL = "https://fundf10.eastmoney.com/jbgk_{code}.html"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) tick-stock-panel/0.3.27"

_FEE_RE = re.compile(
    r"管理费率</th><td>\s*([0-9.]+)%[^<]*</td>.*?托管费率</th><td>\s*([0-9.]+)%[^<]*</td>",
    re.DOTALL,
)


def parse_fee_html(html: str) -> dict[str, float | None]:
    """解析管理费/托管费；任一缺失 -> fee_rate None（不把 — 当 0）。"""
    m = _FEE_RE.search(html)
    if not m:
        return {"fee_rate": None, "management": None, "custody": None}
    mgmt = float(m.group(1)) / 100
    custody = float(m.group(2)) / 100
    return {
        "fee_rate": round(mgmt + custody, 6),
        "management": round(mgmt, 6),
        "custody": round(custody, 6),
    }


def _symbols() -> list[str]:
    if not LATEST.exists():
        raise SystemExit(f"缺少 {LATEST}：先跑 analysis/etf_lifecycle.py")
    payload = json.loads(LATEST.read_text(encoding="utf-8"))
    symbols = [str(it["symbol"]) for it in payload.get("items", []) if it.get("symbol")]
    return sorted(set(symbols))


def _fetch_one(symbol: str, delay: float = 0.2, retries: int = 3) -> dict:
    code = symbol.split(".")[0]
    req = urllib.request.Request(URL.format(code=code), headers={"User-Agent": UA})
    err = ""
    for attempt in range(retries):
        time.sleep(delay)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                html = resp.read().decode("utf-8", "ignore")
            return {"symbol": symbol, **parse_fee_html(html)}
        except urllib.error.HTTPError as exc:
            err = f"HTTP {exc.code}"
            if exc.code in (429, 514) and attempt < retries - 1:
                time.sleep(2.0 * (attempt + 1))
                continue
            break
        except Exception as exc:  # noqa: BLE001 — 单个页面失败不阻断整批
            err = f"{type(exc).__name__}: {str(exc)[:120]}"
            break
    return {"symbol": symbol, "error": err}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true", help="忽略缓存，全量重抓")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--delay", type=float, default=0.2, help="每次请求前的等待秒数")
    args = ap.parse_args()

    cache: dict[str, dict] = {}
    if OUT.exists() and not args.refresh:
        try:
            cache = json.loads(OUT.read_text(encoding="utf-8")).get("funds", {})
        except (OSError, json.JSONDecodeError):
            cache = {}

    symbols = _symbols()
    todo = [s for s in symbols if args.refresh or s not in cache]
    print(f"ETF {len(symbols)} 只，需抓 {len(todo)} 只，缓存 {len(symbols) - len(todo)} 只")

    failed = 0
    if todo:
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=max(1, min(8, args.workers))) as pool:
            futures = {pool.submit(_fetch_one, s, args.delay): s for s in todo}
            for i, fut in enumerate(as_completed(futures), start=1):
                row = fut.result()
                if "error" in row:
                    failed += 1
                    print(f"  [{i}/{len(todo)}] {row['symbol']} 失败: {row['error']}")
                    continue
                cache[row["symbol"]] = {
                    "fee_rate": row["fee_rate"],
                    "management": row["management"],
                    "custody": row["custody"],
                    "fetched_at": datetime.now().strftime("%Y-%m-%d"),
                }
                if i % 50 == 0 or i == len(todo):
                    print(f"  [{i}/{len(todo)}] {time.time() - t0:.1f}s")
        # 失败项不写入 null，下次仍会重试
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps({
            "source": "fundf10.eastmoney.com/jbgk_{code}.html（管理费+托管费，年化）",
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "funds": cache,
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"写入 {OUT}：{len(cache)} 只，失败 {failed} 只")
    else:
        print("全部命中缓存，未发起请求")


if __name__ == "__main__":
    main()
