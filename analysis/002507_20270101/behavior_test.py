"""处置效应/锚定的可证伪检验：回本穿越、套牢比例、估值锚回撤后的前瞻收益。"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import polars as pl

sys.path.insert(0, r"D:\DSH\tick-stock-panel")
sys.path.insert(0, r"D:\DSH\tick-stock-panel\backend")
sys.path.insert(0, r"D:\DSH\tick-stock-panel\analysis\002507_20270101")

from analysis._osfe_lib import chip_state  # noqa: E402
from behavior import build  # noqa: E402

HERE = Path(__file__).resolve().parent


def stats(x: np.ndarray, label: str) -> str:
    x = x[np.isfinite(x)]
    if len(x) == 0:
        return f"{label}: 无样本"
    return (f"{label}: N={len(x):>4d}  均值 {np.mean(x)*100:+6.2f}%  中位 {np.median(x)*100:+6.2f}%  "
            f"胜率 {np.mean(x > 0)*100:5.1f}%")


def main():
    df = build()
    close = df["adj_close"].to_numpy()
    high = df["adj_high"].to_numpy()
    low = df["adj_low"].to_numpy()
    vol = df["volume"].to_numpy()
    to = df["turnover_rate"].to_numpy()
    n = len(close)

    evals = np.arange(n)
    st = chip_state(close, high, low, vol, to, evals)
    gap = st["cost_gap"]
    prof = st["profit"]
    dates = df["date"].to_numpy()

    fwd = {}
    for h in (20, 60, 120):
        f = np.full(n, np.nan)
        f[:-h] = close[h:] / close[:-h] - 1
        fwd[h] = f

    # 从「被套」翻到「回本」的那一天（gap 由正转非正）
    cross_up = np.zeros(n, dtype=bool)
    cross_dn = np.zeros(n, dtype=bool)
    for i in range(1, n):
        if np.isfinite(gap[i - 1]) and np.isfinite(gap[i]):
            if gap[i - 1] > 0 and gap[i] <= 0:
                cross_up[i] = True
            if gap[i - 1] <= 0 and gap[i] > 0:
                cross_dn[i] = True
    # 只看 2013 年以后（上市两年后，筹码模型热身完成）
    warm = np.arange(n) >= 500

    print("样本区间", dates[0], "→", dates[-1], " 有效观测", int(warm.sum()))
    print("\n【1】回本穿越（现价从低于平均成本翻到高于平均成本）")
    for h in (20, 60, 120):
        print("  " + stats(fwd[h][warm], "全样本"))
        print("  " + stats(fwd[h][cross_up & warm], "回本日（gap 由正转负）"))
        print("  " + stats(fwd[h][cross_dn & warm], "再次跌破成本线（gap 由负转正）"))
    print("  回本日次数:", int((cross_up & warm).sum()), " 再次跌破次数:", int((cross_dn & warm).sum()))

    print("\n【2】套牢比例（profit 越低 = 上方套牢筹码越多）")
    for lo, hi, lab in [(0.0, 0.2, "获利盘<20%"), (0.2, 0.5, "20-50%"), (0.5, 0.8, "50-80%"), (0.8, 1.01, ">80%")]:
        m = (prof >= lo) & (prof < hi) & warm
        line = f"  {lab:10s} 60日后：" + stats(fwd[60][m], "").replace(": N=", " N=")
        line += f"  250日无"
        print(line + f"  (N={int(m.sum())})")

    print("\n【3】估值锚：PE 跌破自身 3 年中位数 25% 之后")
    panel = pl.read_parquet(Path(r"D:\DSH\A-Share\Data\panel\002507.parquet")).with_columns(
        pl.col("date").cast(pl.Date)).sort("date")
    pe = panel["pe_ttm"].to_numpy()
    med = panel["pe_ttm"].rolling_median(window_size=750, min_samples=250).to_numpy()
    ratio = pe / med
    mask = (ratio < 0.75)
    p_date = panel["date"].to_numpy()
    # 用同一序列构造前瞻收益（PE 面板与复权价对齐）
    c_p = panel["close_qfq"].to_numpy()
    f60 = np.full(len(c_p), np.nan)
    f60[:-60] = c_p[60:] / c_p[:-60] - 1
    f250 = np.full(len(c_p), np.nan)
    f250[:-250] = c_p[250:] / c_p[:-250] - 1
    m = mask & np.isfinite(f60)
    print(stats(f60[m], "  PE<0.75×3年中位 未来60日"))
    print(stats(f60[np.isfinite(f60)], "  全样本 未来60日"))
    m2 = mask & np.isfinite(f250)
    print(stats(f250[m2], "  PE<0.75×3年中位 未来250日"))
    print(stats(f250[np.isfinite(f250)], "  全样本 未来250日"))
    print("  该状态出现天数:", int(mask.sum()))
    # 状态之后 PE 是否回归到中位数
    hits = 0
    for i in np.where(mask)[0]:
        if i + 250 < len(pe) and np.isfinite(med[i]):
            if pe[i:i + 250].max() >= med[i] * 0.95:
                hits += 1
    print(f"  250 个交易日内 PE 回到 0.95×当期锚的比例: {hits}/{int(mask.sum())} = {hits/max(int(mask.sum()),1):.0%}")

    out = pl.DataFrame({
        "date": dates, "close": close, "cost_gap": gap, "profit": prof,
        "fwd60": fwd[60],
    })
    out.write_parquet(HERE / "behavior_panel.parquet", compression="zstd")
    print("\n已写 behavior_panel.parquet")


if __name__ == "__main__":
    main()
