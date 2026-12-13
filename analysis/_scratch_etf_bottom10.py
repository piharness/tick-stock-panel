"""从 /etf-lifecycle 的「底部形成」里筛 10 只：漏斗 + 重仓股重叠。

数据：`data/etf_lifecycle/latest.json`（GET /api/etf-lifecycle 的原文件）。
口径：状态由 analysis/etf_lifecycle.py 按各 ETF 自身不复权收盘价、θ=25% 计算。

漏斗
----
352 只底部形成 → 成交额 ≥5000 万（页面默认）101 只 → ≥1 亿 69 只
→ 上市 ≥500 日、回撤 −30%~−60%、距低 ≤18%、RS 分位 ≥10%：30 只 / 14 主题
→ 主题去重 → 人工按驱动分散与重仓股重叠挑 10 只。
"""
from __future__ import annotations

import itertools
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "data" / "etf_lifecycle" / "latest.json"

PICKS = ["510500.SH", "512100.SH", "159852.SZ", "159819.SZ", "512760.SH",
         "512710.SH", "159766.SZ", "159796.SZ", "516150.SH", "512200.SH"]


def main() -> None:
    doc = json.loads(SRC.read_text(encoding="utf-8"))
    items = doc["items"]
    print("as_of", doc["as_of"])

    bf = [x for x in items if x["state"] == "bottom_forming"]
    print(f"0 state=bottom_forming: {len(bf)}")
    a = [x for x in bf if (x["amount"] or 0) >= 5e7]
    print(f"1 额≥5000万: {len(a)}  主题 {len({x['theme'] for x in a})}")
    b = [x for x in a if (x["amount"] or 0) >= 1e8]
    print(f"2 额≥1亿: {len(b)}  主题 {len({x['theme'] for x in b})}")
    c = [x for x in b if x["bars"] >= 500 and -0.60 <= x["drawdown"] <= -0.30
         and x["dist_from_low"] <= 0.18 and (x["rs_pct"] or 0) >= 0.10]
    print(f"3 硬门槛: {len(c)}  主题 {len({x['theme'] for x in c})}")

    best: dict[str, dict] = {}
    for x in c:
        t = x["theme"]
        if t not in best or (x["amount"] or 0) > (best[t]["amount"] or 0):
            best[t] = x
    print(f"4 主题去重: {len(best)}")

    print("\n十只：")
    by_symbol = {x["symbol"]: x for x in items}
    picks = [by_symbol[s] for s in PICKS]
    for x in picks:
        low = x["last"] / (1 + x["dist_from_low"])
        conf = x["last"] * (1 + x["toward_pct"])
        print(f"  {x['symbol']:<10}{x['name']:<18}{x['theme']:<8}"
              f"额{(x['amount'] or 0)/1e8:6.1f}亿 回撤{x['drawdown']*100:6.1f}% "
              f"距低{x['dist_from_low']*100:5.1f}% 还差{x['toward_pct']*100:5.1f}% "
              f"RS{(x['rs_pct'] or 0)*100:4.0f}  低{low:.3f} 确认{conf:.3f}")

    def codes(x: dict) -> set[str]:
        return set((x.get("holdings") or {}).get("codes") or [])

    print("\n十只内部重仓股重叠（top10 交集 / 较小集合）：")
    hit = False
    for a1, b1 in itertools.combinations(picks, 2):
        ca, cb = codes(a1), codes(b1)
        if not ca or not cb:
            continue
        ov = len(ca & cb) / min(len(ca), len(cb))
        if ov >= 0.4:
            hit = True
            print(f"  {a1['name']:<18}{b1['name']:<18}{ov:.0%}")
    if not hit:
        print("  无 ≥40% 的重叠")


if __name__ == "__main__":
    main()
