"""ETF 前十大重仓股（天天基金 pingzhongdata）—— 供决策台的「持仓」展开用。

## 数据源与限制

天天基金 `pingzhongdata/<code>.js` 里的 `stockCodesNew` 只给**前十大重仓股**，
按持仓占比降序，**不含权重数值**。所以页面只能写「前十大，按占比降序」，
不能写「占比 12.3%」——那是编的。

## 为什么单独一个脚本

它是唯一需要联网、且会被反爬的环节。放进 `etf_intraday.py`（盘后必跑）会让
整条产出链因为一次 403 就失败。这里独立跑、单独落盘，读不到就是没有。

## 用法

    python analysis/etf_holdings.py            # 增量：已有缓存的跳过
    python analysis/etf_holdings.py --refresh  # 全量重拉
    python analysis/etf_holdings.py --limit 20 # 只拉前 20 只（试跑）

输出：data/etf_intraday/holdings.json
"""
from __future__ import annotations

import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = DATA / "etf_intraday" / "holdings.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
URL = "https://fund.eastmoney.com/pingzhongdata/{code}.js"


def _grab_list(js: str, key: str) -> list[str]:
    m = re.search(key + r"\s*=\s*(\[.*?\]);", js, re.S)
    if not m:
        return []
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return []


def _grab_str(js: str, key: str) -> str | None:
    m = re.search(key + r'\s*=\s*"([^"]*)"', js)
    return m.group(1) if m else None


def _to_symbol(code: str) -> str | None:
    """天天基金的市场号：0=深，1=沪。也兼容 6 位纯代码。"""
    if "." in code:
        mk, num = code.split(".", 1)
        return f"{num}.{'SH' if mk == '1' else 'SZ'}" if num.isdigit() and len(num) == 6 else None
    if code.isdigit() and len(code) == 6:
        return f"{code}.{'SH' if code[0] in '56' else 'SZ'}"
    return None


def fetch_one(sym: str) -> tuple[str, list[str] | None, str | None]:
    import httpx  # 本仓用 httpx（与后端同栈），venv 里没有 requests

    code = sym.split(".")[0]
    try:
        r = httpx.get(URL.format(code=code), headers={"User-Agent": UA},
                      timeout=12, follow_redirects=True)
        r.encoding = "utf-8"          # 必须在访问 .text 之前设，否则 httpx 抛错
        js = r.text
        if r.status_code != 200 or len(js) < 200:
            return sym, None, f"HTTP {r.status_code} len={len(js)}"
        raw = _grab_list(js, "stockCodesNew") or _grab_list(js, "stockCodes")
        codes = [s for s in (_to_symbol(x) for x in raw) if s]
        name = _grab_str(js, "fS_name")
        return sym, codes, name
    except Exception as exc:  # noqa: BLE001 —— 单只失败不能拖垮整批
        return sym, None, str(exc)[:60]


def universe() -> list[str]:
    """今天有资格被点开的 ETF：当日扫描的载体 + 池子里成交额达标的。"""
    out: set[str] = set()
    w = DATA / "etf_watch" / "latest.json"
    if w.exists():
        d = json.loads(w.read_text(encoding="utf-8"))
        for x in d.get("industries", []):
            if x.get("best_symbol"):
                out.add(x["best_symbol"])
    pool = DATA / "etf_intraday" / "latest.json"
    if pool.exists():
        d = json.loads(pool.read_text(encoding="utf-8"))
        for r in d.get("etf_pool", []):
            out.add(r["symbol"])
    return sorted(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    names: dict[str, str] = {}
    inst = DATA / "instruments" / "instruments.parquet"
    if inst.exists():
        d = pl.read_parquet(inst)
        if "name" in d.columns:
            names = dict(zip(d["symbol"].to_list(), d["name"].to_list()))

    prev: dict = {}
    if OUT.exists() and not args.refresh:
        prev = json.loads(OUT.read_text(encoding="utf-8")).get("items", {})

    todo = [s for s in universe() if s not in prev]
    if args.limit:
        todo = todo[: args.limit]
    print(f"universe={len(prev) + len(todo)}  todo={len(todo)}", flush=True)

    items = dict(prev)
    bad = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_one, s): s for s in todo}
        for i, fu in enumerate(as_completed(futs), 1):
            sym, codes, extra = fu.result()
            if codes:
                items[sym] = dict(codes=codes, fund=extra,
                                  names=[names.get(c) or c.split(".")[0] for c in codes])
            else:
                bad.append((sym, extra))
            if i % 50 == 0 or i == len(todo):
                print(f"  {i}/{len(todo)}  ok={len(items)}  fail={len(bad)}  {time.time()-t0:.0f}s", flush=True)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(dict(
        built_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        source="天天基金 pingzhongdata，仅前十大重仓股、按占比降序、无权重数值",
        items=items,
    ), ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {OUT}  items={len(items)}  fail={len(bad)}  {time.time()-t0:.0f}s")
    if bad:
        print("failed sample:", bad[:5])


if __name__ == "__main__":
    main()
