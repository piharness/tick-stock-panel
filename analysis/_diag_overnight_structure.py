"""隔夜负收益是真的结构，还是这只标的的偶然？——分布 + 同赛道对照。

上面算出「日内 +0.511%/日、隔夜 −0.209%/日」，若成立，倒 T（吃日内）必然亏、
「收盘卖次日开盘买」（吃隔夜）必然赚。但这类结论最容易死在两件事上：
  ① 负偏是「多数小负 + 少数大正」，一次高开吃掉几十次；
  ② 只是这一只、这一段的 drift，不是结构。
"""

from __future__ import annotations

import sys
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.etf_adjust import load_adjusted  # noqa: E402

TARGETS = {"588170.SH": "科创半导体", "512480.SH": "半导体国联安", "159995.SZ": "芯片华夏",
           "588200.SH": "科创芯片", "512760.SH": "半导体设备"}


def pct(xs: list[float], q: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, int(len(s) * q))]


def main() -> None:
    d = load_adjusted(ROOT / "data")
    print(f"{'标的':<12}{'n':>6}{'隔夜均值':>10}{'t':>7}{'日内均值':>10}{'t':>7}"
          f"{'隔夜p5':>9}{'隔夜p95':>9}{'隔夜最大':>10}{'卖隔夜连亏':>11}")
    for sym, name in TARGETS.items():
        f = (d.filter(pl.col("symbol") == sym).sort("date")
             .with_columns(pl.col("close").shift(1).alias("pc")).drop_nulls("pc"))
        if f.height < 60:
            continue
        on = [(r["open"] / r["pc"] - 1) for r in f.iter_rows(named=True)]
        iday = [(r["close"] / r["open"] - 1) for r in f.iter_rows(named=True)]
        m1 = sum(on) / len(on)
        sd1 = (sum((x - m1) ** 2 for x in on) / (len(on) - 1)) ** 0.5
        m2 = sum(iday) / len(iday)
        sd2 = (sum((x - m2) ** 2 for x in iday) / (len(iday) - 1)) ** 0.5
        # 卖隔夜（收盘卖、次日开盘买）的连续亏损：模拟每日复利，找最长回撤段
        equity, peak, worst = 1.0, 1.0, 0.0
        for x in on:
            equity *= (1 - x)          # 卖出隔夜 ⇒ 收益 = −隔夜
            peak = max(peak, equity)
            worst = min(worst, equity / peak - 1)
        print(f"{name:<12}{f.height:>6}{m1 * 1e2:>9.3f}%{m1 / (sd1 / f.height ** 0.5):>7.2f}"
              f"{m2 * 1e2:>9.3f}%{m2 / (sd2 / f.height ** 0.5):>7.2f}"
              f"{pct(on, 0.05) * 1e2:>8.1f}%{pct(on, 0.95) * 1e2:>8.1f}%"
              f"{max(on) * 1e2:>9.1f}%{worst * 1e2:>10.1f}%")

    print("\n588170 隔夜收益的危险尾部（卖出隔夜 = 每次亏掉这个数）：")
    f = (d.filter(pl.col("symbol") == "588170.SH").sort("date")
         .with_columns(pl.col("close").shift(1).alias("pc")).drop_nulls("pc"))
    rows = [(r["date"], r["open"] / r["pc"] - 1) for r in f.iter_rows(named=True)]
    rows.sort(key=lambda x: -x[1])
    for dt, v in rows[:6]:
        print(f"  {dt} 开盘 {v:+.2%}")
    days = [v for _, v in rows]
    print(f"  隔夜 > +3% 的天数：{sum(1 for v in days if v > 0.03)}/{len(days)}"
          f"；< −3%：{sum(1 for v in days if v < -0.03)}")
    print(f"  隔夜中位 {pct(days, 0.5):+.3%}，均值被尾部拉偏的程度 "
          f"{(sum(days) / len(days) - pct(days, 0.5)) * 1e2:+.3f}pp")

    print("\n同一日内结构在 512480（1822 天，跨 2019–2026）上：")
    f2 = (d.filter(pl.col("symbol") == "512480.SH").sort("date")
          .with_columns(pl.col("close").shift(1).alias("pc")).drop_nulls("pc"))
    for tag, seg in (("全样本", f2), ("2019–2021", f2.filter(pl.col("date") < "2022-01-01")),
                     ("2022–2024", f2.filter((pl.col("date") >= "2022-01-01")
                                             & (pl.col("date") < "2025-01-01"))),
                     ("2025–2026", f2.filter(pl.col("date") >= "2025-01-01"))):
        on = [(r["open"] / r["pc"] - 1) for r in seg.iter_rows(named=True)]
        iday = [(r["close"] / r["open"] - 1) for r in seg.iter_rows(named=True)]
        m1, m2 = sum(on) / len(on), sum(iday) / len(iday)
        s1 = (sum((x - m1) ** 2 for x in on) / (len(on) - 1)) ** 0.5
        s2 = (sum((x - m2) ** 2 for x in iday) / (len(iday) - 1)) ** 0.5
        print(f"  {tag:<10} n={len(on):>4}  隔夜 {m1 * 1e2:+.3f}% (t={m1 / (s1 / len(on) ** 0.5):+.2f})"
              f"   日内 {m2 * 1e2:+.3f}% (t={m2 / (s2 / len(iday) ** 0.5):+.2f})")


if __name__ == "__main__":
    main()
