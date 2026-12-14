"""588170 隔夜 / 日内分解 + 分段验证：倒 T 到底有没有形状。

关键：倒 T 只吃「日内」、不吃「隔夜」。所以必须把日收益拆成
    隔夜 = open/prev_close − 1
    日内 = close/open − 1
并且分段（上行期 / 下跌反弹期）—— 单段的正负可能是 drift 而不是结构。
"""

from __future__ import annotations

import sys
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.etf_adjust import load_adjusted  # noqa: E402

SYM = "588170.SH"
COST = 0.0002


def stats(xs: list[float]) -> tuple[int, float, float]:
    n = len(xs)
    if n < 3:
        return n, float("nan"), float("nan")
    m = sum(xs) / n
    sd = (sum((x - m) ** 2 for x in xs) / (n - 1)) ** 0.5
    return n, m, (m / (sd / n ** 0.5) if sd else float("nan"))


def block(tag: str, f: pl.DataFrame) -> None:
    on = [(r["open"] / r["pc"] - 1) for r in f.iter_rows(named=True) if r["pc"]]
    iday = [(r["close"] / r["open"] - 1) for r in f.iter_rows(named=True) if r["open"]]
    n1, m1, t1 = stats(on)
    n2, m2, t2 = stats(iday)
    print(f"\n[{tag}] {f.height} 天  {f['date'][0]} ~ {f['date'][-1]}")
    print(f"  隔夜（前收→开）  n={n1:>3}  {m1:+.3%}/日  t={t1:>6.2f}  累计 {(1 + m1) ** n1 - 1:+.1%}")
    print(f"  日内（开到收）    n={n2:>3}  {m2:+.3%}/日  t={t2:>6.2f}  累计 {(1 + m2) ** n2 - 1:+.1%}")
    # 倒 T 的两种买回点
    oc = [(r["open"] - r["close"]) / r["open"] for r in f.iter_rows(named=True) if r["open"]]
    n3, m3, t3 = stats(oc)
    print(f"  开盘卖→收盘买    n={n3:>3}  {m3 * 1e4:+.1f} bp/笔  t={t3:>6.2f}（扣费前）")
    xs = []
    rows = list(f.iter_rows(named=True))
    for i in range(len(rows) - 1):
        r, nx = rows[i], rows[i + 1]
        if r["close"] <= 0 or nx["open"] <= 0:
            continue
        xs.append((r["close"] - nx["open"]) / r["close"])
    n4, m4, t4 = stats(xs)
    print(f"  收盘卖→次日开盘买 n={n4:>3}  {m4 * 1e4:+.1f} bp/笔  t={t4:>6.2f}（扣费前）")


def main() -> None:
    d = (load_adjusted(ROOT / "data")
         .filter(pl.col("symbol") == SYM).sort("date")
         .with_columns(pl.col("close").shift(1).alias("pc")))
    f = d.filter(pl.col("pc").is_not_null())
    block("全样本", f)
    block("上行期 2025-04~2026-07-09", f.filter(pl.col("date") <= "2026-07-09"))
    block("下跌+反弹 2026-07-10~", f.filter(pl.col("date") > "2026-07-09"))
    block("最近 40 日", f.tail(40))

    print("\n阈值版（日内触及 +X% 卖、收盘买回、扣 2bp）：分段")
    for tag, seg in (("上行期", f.filter(pl.col("date") <= "2026-07-09")),
                     ("下跌+反弹", f.filter(pl.col("date") > "2026-07-09"))):
        line = [f"{tag}:"]
        for thr in (0.03, 0.05, 0.06):
            rs = []
            for r in seg.iter_rows(named=True):
                if r["pc"] and r["high"] / r["pc"] - 1 >= thr:
                    sell = r["pc"] * (1 + thr)
                    rs.append((sell - r["close"]) / sell - COST)
            n, m, t = stats(rs)
            line.append(f"+{thr:.0%}: {m * 1e4:+.0f}bp (n={n}, t={t:.1f})")
        print("  " + "  ".join(line))


if __name__ == "__main__":
    main()
