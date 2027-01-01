"""002507 行为金融侧：筹码成本分布（套牢盘）、持仓年龄、估值锚迁移。

筹码内核复用仓库唯一实现 backend/app/indicators/levels.py::compute_chip_distribution
与 analysis/_osfe_lib.py::chip_state，保证与生产口径一致。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(r"D:\DSH\tick-stock-panel")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from analysis._osfe_lib import chip_state  # noqa: E402
from app.indicators.levels import compute_chip_distribution  # noqa: E402

HERE = Path(__file__).resolve().parent
ASHARE = Path(r"D:\DSH\A-Share\Data")
SYM = "002507.SZ"


def build():
    a = pl.read_parquet(ASHARE / "daily" / "stock" / "002507.parquet").with_columns(pl.col("date").cast(pl.Date))
    a = a.select(["date", "open", "high", "low", "close", "volume", "close_qfq", "float_shares"]).sort("date")
    tick = pl.read_parquet(HERE / "daily.parquet").filter(pl.col("date") > a["date"].max()).sort("date")
    tick = tick.select(["date", "open", "high", "low", "close", "volume"]).with_columns(
        pl.lit(None, dtype=pl.Float64).alias("close_qfq"),
        pl.lit(1153719028.0).alias("float_shares"),
        (pl.col("volume") * 100).alias("volume"),  # tick 项目 kline_daily 的 volume 单位是「手」
    )
    df = pl.concat([a, tick], how="vertical_relaxed").sort("date")

    # 前复权（含 2026-12-28 那次 0.20 除息）
    df = df.with_columns(
        pl.when(pl.col("date") <= pl.date(2026, 11, 20))
        .then(pl.col("close_qfq") / 1.016543)
        .otherwise(pl.when(pl.col("date") < pl.date(2026, 12, 28)).then(pl.col("close") / 1.016543).otherwise(pl.col("close")))
        .alias("adj_close")
    )
    mult = pl.col("adj_close") / pl.col("close")
    df = df.with_columns(
        (pl.col("high") * mult).alias("adj_high"),
        (pl.col("low") * mult).alias("adj_low"),
        (pl.col("volume") / pl.col("float_shares") * 100).alias("turnover_rate"),
    )
    return df


def age_stats(df: pl.DataFrame, asof: int) -> dict:
    """持有年龄结构：w_i = vol_i * prod(1-t_k)，age = asof - i。"""
    h = df["adj_high"].to_numpy()
    l = df["adj_low"].to_numpy()
    v = df["volume"].to_numpy()
    t = np.clip(np.nan_to_num(df["turnover_rate"].to_numpy()) / 100.0, 0, 0.999999)
    n = len(v)
    age_w = {}
    acc = 1.0
    for i in range(asof, -1, -1):
        w = v[i] * acc
        if w > 0:
            age_w[asof - i] = age_w.get(asof - i, 0.0) + w
        acc *= (1 - t[i])
    tot = sum(age_w.values())
    ages = np.array(sorted(age_w))
    ws = np.array([age_w[k] for k in ages])
    cw = np.cumsum(ws) / tot
    q = {p: int(ages[np.searchsorted(cw, p)]) for p in (0.5, 0.8, 0.9)}
    return {
        "total_weight": tot,
        "median_age_d": q[0.5],
        "p80_age_d": q[0.8],
        "p90_age_d": q[0.9],
        "share_gt_250d": float(ws[ages > 250].sum() / tot),
        "share_gt_500d": float(ws[ages > 500].sum() / tot),
        "share_gt_1000d": float(ws[ages > 1000].sum() / tot),
    }


def main():
    df = build()
    close = float(df["adj_close"][-1])
    print("样本", df["date"].min(), "→", df["date"].max(), " 行数", df.height, " 收盘(复权)", round(close, 3))

    core = df.select([
        pl.col("adj_high").alias("high"), pl.col("adj_low").alias("low"),
        pl.col("adj_close").alias("close"), pl.col("volume"), pl.col("turnover_rate"),
    ])
    chip = compute_chip_distribution(core, bins=40)
    print("profit_ratio(获利盘)", round(chip["profit_ratio"], 4),
          " trapped_ratio(套牢盘)", round(chip["trapped_ratio"], 4),
          " 平均成本", round(chip["avg_cost"], 3),
          " POC", chip["poc"], " 集中度", round(chip["concentration"], 3))
    print("近处套牢密度", {k: round(v, 4) for k, v in chip["overhead"].items()})

    # OS / FE / cost_gap（与 OSFE 研究同一口径）
    st = chip_state(
        core["close"].to_numpy(), core["high"].to_numpy(), core["low"].to_numpy(),
        core["volume"].to_numpy(), core["turnover_rate"].to_numpy(),
        np.array([core.height - 1]),
    )
    print("OS(上方10%真空度)", round(float(st["os"][0]), 4),
          " FE(近价老筹码占比)", round(float(st["fe"][0]), 4),
          " cost_gap", round(float(st["cost_gap"][0]), 4),
          " os20", round(float(st["os20"][0]), 4))

    ag = age_stats(df, df.height - 1)
    print("持仓年龄：", {k: (round(v, 4) if isinstance(v, float) else v) for k, v in ag.items()})

    # 分价位：现价上方各带还压着多少筹码（复权口径）
    prices = np.array(chip["prices"])
    weights = np.array(chip["weights"])
    for lo, hi, lab in [(close, close * 1.05, "+0~5%"), (close * 1.05, close * 1.10, "+5~10%"),
                        (close * 1.10, close * 1.20, "+10~20%"), (close * 1.20, close * 1.40, "+20~40%"),
                        (close * 1.40, 1e9, ">+40%"), (0, close, "现价以下")]:
        m = (prices >= lo) & (prices < hi)
        print(f"  筹码落在 {lab:8s}: {weights[m].sum():.3f}")

    # 历史：每年末的 profit_ratio / avg_cost / 现价
    rows = []
    dates = df["date"].to_numpy()
    for y in range(2016, 2027):
        sub = df.filter(pl.col("date").dt.year() == y)
        if sub.is_empty():
            continue
        i = int(np.where(dates == sub["date"][-1])[0][0])
        ch = compute_chip_distribution(core.head(i + 1), bins=40)
        if ch is None:
            continue
        rows.append({"年末": y, "复权收盘": round(float(df["adj_close"][i]), 2),
                     "获利盘": round(ch["profit_ratio"], 3), "套牢盘": round(ch["trapped_ratio"], 3),
                     "平均成本": round(ch["avg_cost"], 2), "POC": ch["poc"]})
    print("\n历年末筹码结构：")
    print(pl.DataFrame(rows).to_pandas().to_string(index=False))

    # 换手充分度：关键区间累计换手
    for start, lab in [("2021-02-19", "2021 最高点以来"), ("2022-01-04", "2022 年以来"),
                       ("2023-01-03", "2023 年以来"), ("2024-01-02", "2024 年以来")]:
        s = df.filter(pl.col("date") >= pl.date(int(start[:4]), int(start[5:7]), int(start[8:10])))
        print(f"  {lab}: 累计换手 {s['turnover_rate'].sum()/100:.2f} 倍流通盘, 交易日 {s.height}")

    # 套牢筹码的年龄结构
    v = df["volume"].to_numpy(); t = np.clip(np.nan_to_num(df["turnover_rate"].to_numpy()) / 100.0, 0, 0.999999)
    h = df["adj_high"].to_numpy(); l = df["adj_low"].to_numpy()
    n = df.height - 1
    acc = 1.0
    tot = trapped = trapped_old = 0.0
    for i in range(n, -1, -1):
        w = v[i] * acc
        if w > 0:
            tot += w
            span = h[i] - l[i]
            if span > 0:
                above = max(0.0, min(1.0, (h[i] - max(l[i], close)) / span))
                tw = w * above
                trapped += tw
                if n - i > 250:
                    trapped_old += tw
        acc *= (1 - t[i])
    print(f"  套牢筹码占比 {trapped/tot:.3f}；其中持有 >250 交易日的仅 {trapped_old/max(trapped,1e-9):.3f}")

    # 价格锚：不复权高价区间的停留时间
    raw = df.select(["date", "close", "volume"])
    print("\n不复权价格在不同区间的交易日数：")
    for lo, hi in [(30, 1e9), (20, 30), (15, 20), (12, 15), (10, 12), (0, 10)]:
        m = (raw["close"] >= lo) & (raw["close"] < hi)
        print(f"  [{lo:>2}, {hi if hi < 1e8 else '∞'}): {m.sum():>4d} 日")

    # 股东户数
    hn = pl.read_parquet(ROOT / "data" / "shareholder" / "holder_num" / "part.parquet").filter(
        pl.col("code").cast(pl.Utf8).str.contains("002507")).sort("period_end")
    hn = hn.with_columns(pl.col("period_end").str.slice(0, 4).cast(pl.Int32).alias("y"))
    print("\n股东户数（年末）：")
    print(hn.filter(pl.col("period_end").str.slice(5, 2) == "12").tail(8).select(
        ["period_end", "HOLDER_NUM", "AVG_MARKET_CAP"]).to_pandas().to_string(index=False))
    print("户数峰值:", hn.sort("HOLDER_NUM", descending=True).head(3).select(["period_end", "HOLDER_NUM"]).to_pandas().to_string(index=False))

    # 估值锚迁移
    panel = pl.read_parquet(ASHARE / "panel" / "002507.parquet").with_columns(pl.col("date").cast(pl.Date)).sort("date")
    panel = panel.with_columns(pl.col("date").dt.year().alias("y"))
    print("\nPE 年度中位数：")
    print(panel.group_by("y").agg(pl.col("pe_ttm").median().round(1).alias("PE中位"),
                                  pl.col("pb").median().round(2).alias("PB中位")).sort("y").to_pandas().to_string(index=False))

    # 保存分布
    out = pl.DataFrame({"price": chip["prices"], "weight": chip["weights"]})
    out.write_csv(HERE / "chip_distribution_20261231.csv")
    print("\n已写出 chip_distribution_20261231.csv")


if __name__ == "__main__":
    main()
