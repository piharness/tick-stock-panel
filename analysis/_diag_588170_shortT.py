"""588170 倒 T（先卖后买）的形状参数：在哪个幅度卖、什么时候卖、卖飞代价多大。

只做日线可验证的部分：假设"日内触及阈值即成交，收盘买回"，算 bp/笔与 t 值
（不用胜率/盈亏比 —— 只止盈不止损时胜率天然虚高）。

倒 T 对股票型 ETF 可行的制度原因：T+1 限制的是"当日买入不可当日卖出"，
而先卖（用昨日结存）+ 当日买回完全合法，所以底仓 T 只有这一个方向。
"""

from __future__ import annotations

import sys
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.etf_adjust import load_adjusted  # noqa: E402

SYM = "588170.SH"
COST = 0.0001 + 0.0001  # 双边佣金 0.01% ×2，ETF 无印花税；冲击按 0 计（日均 82 亿）


def stats(xs: list[float]) -> tuple[int, float, float]:
    n = len(xs)
    if n < 3:
        return n, float("nan"), float("nan")
    mean = sum(xs) / n
    var = sum((x - mean) ** 2 for x in xs) / (n - 1)
    sd = var ** 0.5
    t = mean / (sd / n ** 0.5) if sd > 0 else float("nan")
    return n, mean, t


def main() -> None:
    d = (load_adjusted(ROOT / "data")
         .filter(pl.col("symbol") == SYM).sort("date")
         .with_columns([
             (pl.col("close") / pl.col("open") - 1).alias("co"),
             (pl.col("high") / pl.col("open") - 1).alias("ho"),
             (pl.col("high") / pl.col("close").shift(1) - 1).alias("hp"),
             (pl.col("close") / pl.col("close").shift(1) - 1).alias("cc"),
             ((pl.col("high") - pl.col("low")) / pl.col("close").shift(1)).alias("amp"),
             ((pl.col("open") - pl.col("close")) / pl.col("open")).alias("oc_gap"),
         ]))
    f = d.drop_nulls()
    print(f"样本 {f.height} 天 {f['date'][0]} ~ {f['date'][-1]}")

    amp = f["amp"].to_list()
    amp.sort()
    print(f"日内振幅（(H−L)/前收）：中位 {amp[len(amp)//2]:.2%}  p75 {amp[int(len(amp)*0.75)]:.2%}  "
          f"p90 {amp[int(len(amp)*0.90)]:.2%}  最大 {amp[-1]:.2%}")
    co = f["co"].to_list()
    n, mean, t = stats(co)
    print(f"收盘/开盘 −1：均值 {mean:+.3%}（t={t:.2f}, n={n}），"
          f"负的天数 {sum(1 for x in co if x < 0)}/{n}")
    oc = f["oc_gap"].to_list()
    n2, mean2, t2 = stats(oc)
    print(f"开盘卖/收盘买（最朴素倒 T，未扣费）：均值 {mean2:+.3%}/笔（t={t2:.2f}, n={n2}）")

    print("\n阈值版：日内触及 +X% 即卖，收盘买回（已扣 {:.0%} 双边）".format(COST))
    print(f"{'阈值':>6}{'触发':>7}{'占比':>8}{'bp/笔':>8}{'t':>7}{'累计bp':>9}")
    for thr in (0.02, 0.025, 0.03, 0.04, 0.05, 0.06):
        rows = []
        for r in f.iter_rows(named=True):
            if r["hp"] is not None and r["hp"] >= thr:
                sell = r["close"] * 0  # placeholder，用前收 ×(1+thr) 更保守
                sell = r["hp"] and (r["close"] / (1 + r["cc"]) if r["cc"] is not None else None)
                px_sell = (r["close"] / (1 + r["cc"])) * (1 + thr)
                ret = (px_sell - r["close"]) / px_sell - COST
                rows.append(ret)
        n3, m3, t3 = stats(rows)
        print(f"{thr:>6.1%}{n3:>7}{n3 / f.height:>8.0%}{m3 * 1e4:>8.1f}{t3:>7.2f}"
              f"{sum(rows) * 1e4:>9.0f}")

    print("\n加过滤：只在前一日涨幅 ≥ 3% 的日子挂单")
    for thr in (0.03, 0.04, 0.05):
        rows = []
        for r in f.iter_rows(named=True):
            if r["cc"] is None or r["cc"] < 0.03:
                continue
            if r["hp"] is not None and r["hp"] >= thr:
                px_sell = (r["close"] / (1 + r["cc"])) * (1 + thr)
                rows.append((px_sell - r["close"]) / px_sell - COST)
        n4, m4, t4 = stats(rows)
        print(f"  阈值 {thr:.0%}: 触发 {n4} 次，{m4 * 1e4:>6.1f} bp/笔（t={t4:.2f}）")

    print("\n卖飞代价：触发当日之后的 3 / 5 日收益（若不买回）")
    for thr in (0.03, 0.05):
        idx = [i for i, r in enumerate(f.iter_rows(named=True))
               if r["hp"] is not None and r["hp"] >= thr]
        for horizon in (3, 5):
            rs = []
            closes = f["close"].to_list()
            for i in idx:
                if i + horizon < len(closes):
                    rs.append(closes[i + horizon] / closes[i] - 1)
            n5, m5, t5 = stats(rs)
            print(f"  阈值 {thr:.0%} / T+{horizon}: n={n5}，均值 {m5:+.2%}（t={t5:.2f}）")


if __name__ == "__main__":
    main()
