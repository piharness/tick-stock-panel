"""H2 全历史验证：早批翻回率能否区分真假启动。

H2 的单波读数（2026-11：失败波翻回率 91% vs 成立波 2.7%）看起来是完全分离，
但那是 n=2。这里把 2023-10 以来**全部事件波**都算一遍：

- 早批 = 波首 −2~+3 日内从下行转入底部形成的个股；
- 翻回 = 早批在 [波首+3, 波首+30] 日内转入下行的比例；
- 每波带上事件判定（成立/失败/待验证），看翻回率在三个组里的分布。

判读标准（预先写下，防事后挑数）：
  - 若成立组的翻回率整体低于失败组、且存在一个把两组分开的阈值 → H2 可升级为
    真假启动的正式判别器（比 10 日持续性规则更早）；
  - 若两组分布重叠 → H2 只能当风险观察，不能当判别器；
  - 待验证波是关键样本：它们的翻回率落在哪一侧，决定「待验证」能否被提前分诊。
"""
from __future__ import annotations

import json
import sys
from datetime import date as _date, timedelta as _td
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.services import stock_state  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
HORIZON_DAYS = 30


def main() -> None:
    data = ROOT / "data"
    ev = pl.read_parquet(data / "stock_state_events.parquet").with_columns(
        pl.col("date").str.to_date()
    )
    tr = pl.read_parquet(data / "stock_state_transitions.parquet")
    waves = stock_state._events(tr)
    rows = []
    for w in waves:
        first = _date.fromisoformat(w["first_date"])
        early = set(ev.filter(
            (pl.col("to") == "bottom_forming") & (pl.col("from") == "downtrend")
            & (pl.col("date") >= first - _td(days=2))
            & (pl.col("date") <= first + _td(days=3))
        )["symbol"].to_list())
        if len(early) < 30:
            continue   # 太小的波没有统计意义，也不进 H2 的登记
        horizon = first + _td(days=HORIZON_DAYS)
        reverted = set(ev.filter(
            (pl.col("symbol").is_in(list(early))) & (pl.col("to") == "downtrend")
            & (pl.col("date") > first + _td(days=3))
            & (pl.col("date") <= horizon)
        )["symbol"].to_list())
        rows.append({
            "wave": w["first_date"], "peak": w["date"], "verdict": w["verdict"],
            "early_n": len(early),
            "revert_rate": round(len(reverted) / len(early), 3),
        })
    rows.sort(key=lambda r: r["wave"])
    for r in rows:
        bar = "█" * int(r["revert_rate"] * 30)
        print(f"{r['wave']}  {r['verdict']:4s}  早批 {r['early_n']:5d}  翻回率 {r['revert_rate']:.0%}  {bar}")

    for grp in ("成立", "失败", "待验证"):
        xs = [r["revert_rate"] for r in rows if r["verdict"] == grp]
        if xs:
            xs2 = sorted(xs)
            print(f"{grp}: n={len(xs)} 中位 {xs2[len(xs2)//2]:.0%} 区间 [{xs2[0]:.0%}, {xs2[-1]:.0%}]")

    out = ROOT / "data" / ".scratch" / "h2_revert_validation.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"saved -> {out}")


if __name__ == "__main__":
    main()
