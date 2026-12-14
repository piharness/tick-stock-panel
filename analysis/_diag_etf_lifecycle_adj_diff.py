"""复权切换的净效应：同一份最新数据上，不复权 vs 前复权的五态判定与分布差异。

用法：`backend/.venv/Scripts/python.exe analysis/_diag_etf_lifecycle_adj_diff.py`
（先跑过 `analysis/etf_lifecycle.py`，本脚本读它产出的复权版 latest.json 做对照）
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle  # noqa: E402

DAILY = ROOT / "data" / "etf_lifecycle" / "daily.parquet"
LATEST = ROOT / "data" / "etf_lifecycle" / "latest.json"


def state_of(frame: pl.DataFrame) -> dict:
    lc = Lifecycle("X", frame.select(["date", "close", "volume"]),
                   DEFAULT_THRESHOLD, with_stats=False)
    st = lc.state
    now = float(lc.close[-1])
    return {
        "state": st.state,
        "drawdown": now / st.run_high - 1 if st.run_high else None,
        "dist_from_low": now / st.run_low - 1 if st.run_low else None,
        "npiv": len(lc.pivots),
    }


def main() -> None:
    latest = json.loads(LATEST.read_text(encoding="utf-8"))
    adj_items = {x["symbol"]: x for x in latest["items"]}
    print(f"复权版 latest.json: {len(adj_items)} 只, as_of={latest['as_of']}, 分布={latest['distribution']}")

    raw = (pl.read_parquet(DAILY)
           .with_columns(pl.col("date").cast(pl.String).str.slice(0, 10))
           .filter((pl.col("close") > 0) & (pl.col("volume") > 0))
           .sort(["symbol", "date"]))

    same, flipped, dd_diff, piv_diff = 0, [], [], []
    dist_raw: dict[str, int] = {}
    for sym in adj_items:
        sub = raw.filter(pl.col("symbol") == sym)
        if sub.height < 500:
            continue
        a = state_of(sub)
        dist_raw[a["state"]] = dist_raw.get(a["state"], 0) + 1
        b = adj_items[sym]
        if a["state"] != b["state"]:
            flipped.append((sym, b.get("name", ""), a["state"], b["state"],
                            a["drawdown"], b["drawdown"]))
        else:
            same += 1
        d_dd = (a["drawdown"] or 0) - (b["drawdown"] or 0)
        if abs(d_dd) > 0.10:
            dd_diff.append((sym, b.get("name", ""), a["drawdown"], b["drawdown"], d_dd))
        if a["npiv"] != b.get("n_pivots", a["npiv"]):
            piv_diff.append((sym, b.get("name", ""), a["npiv"], b.get("n_pivots")))

    print(f"不复权版同口径分布: {dist_raw}")
    print(f"\n状态一致 {same} 只 / 翻转 {len(flipped)} 只 / 回撤差 >10pp {len(dd_diff)} 只")
    if flipped:
        print("\n状态翻转：")
        for r in sorted(flipped, key=lambda x: (x[2], x[1])):
            print(f"  {r[0]:<11}{(r[1] or '')[:9]:<11}{r[2]:>14} -> {r[3]:<14}"
                  f" 回撤 {r[4]:+.1%} -> {r[5]:+.1%}")
    print("\n回撤偏差最大 15 只：")
    dd_diff.sort(key=lambda r: r[4])
    for r in dd_diff[:15]:
        print(f"  {r[0]:<11}{(r[1] or '')[:9]:<11}不复权 {r[2]:>8.1%}  复权 {r[3]:>8.1%}  差 {r[4]:>+7.1%}")


if __name__ == "__main__":
    main()
