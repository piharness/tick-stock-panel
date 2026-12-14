"""全 ETF 截面：「底部形成 / 上行」态之后一天，冲高止盈 vs 拿到收盘（bp/笔，扣 2bp）。

为什么需要这一层：单只 515050 在 bottom_forming 上只有 9 个去重样本（n=9），
「+1.5% 止盈中位 +148bp」是噪音。截面把同样的口径铺到 793 只 ETF 上，
但**同日扎堆**（2026-11-27/30 一天推入 275 只）⇒ 名义 n 不是有效 n，
所以按**月**聚合成一个数再给 t（每月一票，不重叠）。

口径与 `_scratch_515050_nextday.py` 完全一致：T 收盘买入，T+1 一天内了结。
"""
from __future__ import annotations

import sys
from collections import defaultdict

sys.path.insert(0, "backend")

import polars as pl  # noqa: E402

from app.services.market_lifecycle import Lifecycle  # noqa: E402

COST = 0.0002
DEDUP = 60
THRESHOLDS = (0.01, 0.015, 0.02, 0.025, 0.03, 0.04, 0.05)
STATES = ("bottom_forming", "uptrend", "top_forming", "downtrend")


def load() -> pl.DataFrame:
    return (pl.read_parquet("data/etf_lifecycle/daily.parquet")
            .with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
            .sort(["symbol", "date"]))


def main() -> None:
    d = load()
    keep = d.group_by("symbol").len().filter(pl.col("len") >= 500)["symbol"].to_list()
    samples: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for sym in keep:
        s = d.filter(pl.col("symbol") == sym).sort("date")
        try:
            lc = Lifecycle(sym, s.select(["date", "close", "volume"]), 0.25, with_stats=False)
        except Exception:  # noqa: BLE001
            continue
        o = s["open"].to_numpy(); h = s["high"].to_numpy()
        lo = s["low"].to_numpy(); c = s["close"].to_numpy()
        dates = lc.dates
        states = [p.state for p in lc.points]
        last: dict[str, int] = {}
        for i in range(len(states) - 1):
            st = states[i]
            if st not in STATES:
                continue
            if i - last.get(st, -10**9) < DEDUP:
                continue
            last[st] = i
            base = c[i]
            samples[(st, sym)].append({
                "month": dates[i][:7],
                "open": o[i + 1] / base - 1,
                "high": h[i + 1] / base - 1,
                "low": lo[i + 1] / base - 1,
                "close": c[i + 1] / base - 1,
            })

    print(f"ETF 数={len(keep)}  样本（ETF × 去重日后）")
    for st in STATES:
        rows = [r for (s_, _), v in samples.items() if s_ == st for r in v]
        if not rows:
            continue
        t = pl.DataFrame(rows)
        print(f"\n── {st}  名义 n={t.height}  ETF 数={sum(1 for (s_, _) in samples if s_ == st)}  "
              f"月份数={t['month'].n_unique()}")
        for col, label in (("open", "开盘卖"), ("high", "次日最高"), ("low", "次日最低"), ("close", "收盘卖")):
            x = t[col] * 100
            v = x - COST * 100 if col in ("open", "close") else x
            print(f"   {label:8s} 中位={v.median():+6.2f}%  均值={v.mean():+6.2f}%  "
                  f"胜率={(v > 0).sum()/v.len()*100:5.1f}%  p10={v.quantile(0.1):+6.2f}% "
                  f"p90={v.quantile(0.9):+6.2f}%")
        # 逐档：摸到 x 卖在 x，否则收盘；按月聚合给 t
        print(f"   {'规则':8s} {'均值bp':>8s} {'中位bp':>8s} {'月度t':>6s} {'月份':>4s}")
        for x in (0.0,) + THRESHOLDS:
            per_sample, by_month = [], defaultdict(list)
            for r in rows:
                ret = x if (x > 0 and r["high"] >= x) else r["close"]
                bp = (ret - COST) * 10000
                per_sample.append(bp)
                by_month[r["month"]].append(bp)
            m = pl.Series([sum(v) / len(v) for v in by_month.values()])
            se = m.std() / (m.len() ** 0.5) if m.len() > 1 else float("nan")
            tstat = m.mean() / se if se and se > 0 else float("nan")
            name = "收盘卖" if x == 0 else f"止盈{x*100:g}%"
            print(f"   {name:8s} {pl.Series(per_sample).mean():+8.1f} "
                  f"{pl.Series(per_sample).median():+8.1f} {tstat:+6.2f} {m.len():4d}")


if __name__ == "__main__":
    main()
