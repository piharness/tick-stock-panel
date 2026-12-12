"""按 ETF 生命周期页的 753 只清单，补齐 holdings.json 里缺失的前十大重仓。

复用 analysis/etf_holdings.py 的 fetch_one（天天基金 pingzhongdata），
只做增量合并，不覆盖已有条目、不改它的 universe 语义。
"""
from __future__ import annotations

import importlib.util
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
HOLD = ROOT / "data/etf_intraday/holdings.json"
LATEST = ROOT / "data/etf_lifecycle/latest.json"
INST = ROOT / "data/instruments/instruments.parquet"


def load_mod():
    spec = importlib.util.spec_from_file_location("etf_holdings", ROOT / "analysis/etf_holdings.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def main() -> None:
    sys.path.insert(0, str(ROOT / "backend"))
    mod = load_mod()
    latest = json.loads(LATEST.read_text(encoding="utf-8"))
    want = [it["symbol"] for it in latest["items"]]

    hj = json.loads(HOLD.read_text(encoding="utf-8")) if HOLD.exists() else {}
    items = dict(hj.get("items", {}) or {})

    names: dict[str, str] = {}
    d = pl.read_parquet(INST)
    names = dict(zip(d["symbol"].to_list(), d["name"].to_list()))

    todo = [s for s in want if s not in items]
    print(f"目标 {len(want)} 只，已有 {len(items)}，待抓 {len(todo)}", flush=True)

    bad = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(mod.fetch_one, s): s for s in todo}
        for i, fu in enumerate(as_completed(futs), 1):
            sym, codes, extra = fu.result()
            if codes:
                items[sym] = dict(codes=codes, fund=extra,
                                  names=[names.get(c) or c.split(".")[0] for c in codes])
            else:
                bad.append((sym, extra))
            if i % 50 == 0 or i == len(todo):
                print(f"  {i}/{len(todo)} ok={len(items)} fail={len(bad)} {time.time()-t0:.0f}s", flush=True)

    HOLD.write_text(json.dumps(dict(
        built_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        source=hj.get("source") or "天天基金 pingzhongdata，仅前十大重仓股、按占比降序、无权重数值",
        items=items,
    ), ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {HOLD} items={len(items)} fail={len(bad)} {time.time()-t0:.0f}s")


if __name__ == "__main__":
    main()
