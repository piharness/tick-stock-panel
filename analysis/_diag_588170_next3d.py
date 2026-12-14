"""588170 未来 3 个交易日的观察点：量能、均线、分位、同赛道同步性。

不预测方向，只把"哪几个价位在起作用、谁先破"摆出来 —— 每个数字都要能被明天的收盘证伪。
"""

from __future__ import annotations

import sys
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.etf_adjust import load_adjusted  # noqa: E402

SYM = "588170.SH"
PEERS = {"512480.SH": "半导体ETF国联安", "588200.SH": "科创芯片ETF", "159995.SZ": "芯片ETF华夏"}


def main() -> None:
    d = load_adjusted(ROOT / "data")
    f = (d.filter(pl.col("symbol") == SYM).sort("date")
         .with_columns((pl.col("close") * pl.col("volume") / 1e8).alias("amt")))
    c = f["close"].to_list()
    print(f"最近 8 个交易日（{SYM}）：")
    tail = f.tail(8).select(["date", "open", "high", "low", "close", "amt"])
    for r in tail.iter_rows(named=True):
        print(f"  {r['date']} O{r['open']:.3f} H{r['high']:.3f} L{r['low']:.3f} "
              f"C{r['close']:.3f}  额 {r['amt']:.0f} 亿")

    ma = {n: sum(c[-n:]) / n for n in (5, 10, 20) if len(c) >= n}
    print("\n均线：" + " / ".join(f"MA{n}={v:.4f}" for n, v in ma.items())
          + f" / 现价 {c[-1]:.4f}")

    low, high = 0.579, 0.938
    for tag, p in (("反弹 0.382 分位", high - (high - low) * 0.382),
                   ("反弹 0.500 分位", (high + low) / 2),
                   ("反弹 0.618 分位", high - (high - low) * 0.618)):
        print(f"{tag} = {p:.4f}（距今 {(p / c[-1] - 1) * 100:+.1f}%）")

    print(f"\n12-10 收盘顶 0.831（距今 {(0.831 / c[-1] - 1) * 100:+.1f}%）"
          f" / 盘中高 0.938（{(0.938 / c[-1] - 1) * 100:+.1f}%）")
    print(f"状态机确认线 0.7479（距今 {(0.7479 / c[-1] - 1) * 100:+.1f}%）")

    print("\n量能衰减：")
    for r in f.tail(5).iter_rows(named=True):
        print(f"  {r['date']} {r['amt']:.0f} 亿")

    print("\n同赛道近 3 日（复权收益）：")
    for sym, name in PEERS.items():
        sub = d.filter(pl.col("symbol") == sym).sort("date").tail(4)
        if sub.height < 4:
            continue
        cs = sub["close"].to_list()
        r = [f"{(cs[i] / cs[i - 1] - 1) * 100:+.2f}%" for i in range(1, len(cs))]
        print(f"  {sym} {name:<14} {' '.join(r)}   现价 {cs[-1]:.3f}")

    print(f"\n本标的近 3 日：")
    cs = c[-4:]
    print("  " + " ".join(f"{(cs[i] / cs[i - 1] - 1) * 100:+.2f}%" for i in range(1, len(cs))))

    # 大盘同日
    idx = load_adjusted(ROOT / "data")
    for sym in ("510300.SH", "588000.SH"):
        sub = idx.filter(pl.col("symbol") == sym).sort("date").tail(4)
        if sub.height < 4:
            continue
        cs2 = sub["close"].to_list()
        print(f"  {sym} " + " ".join(f"{(cs2[i] / cs2[i - 1] - 1) * 100:+.2f}%"
                                     for i in range(1, len(cs2))))


if __name__ == "__main__":
    main()
