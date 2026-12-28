"""主板「250 日直线横盘 + 出清快 + 套牢少」修正筛选（2026-12-28）。

上一版用 20/120 日平坦度，250 日图里仍有一段大前高（19 只的 250 日箱体中位
107.5%），所以用户看图仍觉得「很多套牢盘」。本脚本把 **250 日箱体** 作为硬门槛：

  range250 = max(close, 250) / min(close, 250) - 1

硬条件：
  - 主板、非 ST、上市 ≥500 交易日、20 日均成交额 ≥3000 万、流通市值 20–300 亿；
  - 250 日箱体 ≤26%；
  - bottom_forming；
  - 出清：自 250 日高点累计换手 ≥150%；
  - 套牢少：profit ≥0.50、OS ≥0.65、成本差 ≤0.05；
  - 观察用：同时输出「去掉累计换手条件」的 4 只，以及「纯直线但 top_forming」的对照。

不是收益预测；OS/FE 的 alpha 结论见 docs/osfe-result.md（REJECT）。
产物：data/.scratch/mainboard_straight_flat_20261228.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "analysis"))
from _osfe_lib import chip_state

OUT = ROOT / "data" / ".scratch" / "mainboard_straight_flat_20261228.json"
START, END = "2023-11-01", "2026-12-28"
MAIN = ("600", "601", "603", "605", "000", "001", "002", "003")


def load() -> pd.DataFrame:
    con = duckdb.connect()
    con.execute("PRAGMA threads=8")
    q = f"""
    select symbol, date, high, low, close, volume, amount, turnover_rate, raw_close
    from read_parquet('{ROOT.as_posix()}/data/kline_daily_enriched/date=*/part.parquet')
    where date >= DATE '{START}' and date <= DATE '{END}' and close > 0 and volume > 0
    """
    df = con.execute(q).df()
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values(["symbol", "date"])


def build(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for sym, g in df.groupby("symbol", sort=False):
        g = g.sort_values("date").reset_index(drop=True)
        n = len(g)
        if n < 500 or g["date"].iloc[-1] != pd.Timestamp(END):
            continue
        c = g["close"].astype(float)
        r = c.pct_change()
        tail250 = c.tail(250)
        hi_pos = int(g.tail(250)["close"].idxmax())
        seg = g.loc[hi_pos:n - 1]
        row = {
            "symbol": sym,
            "raw_close": float(g["raw_close"].iloc[-1]),
            "range250": float(tail250.max() / tail250.min() - 1),
            "range120": float(c.tail(120).max() / c.tail(120).min() - 1),
            "range60": float(c.tail(60).max() / c.tail(60).min() - 1),
            "r60": float(c.iloc[-1] / c.iloc[-61] - 1),
            "r120": float(c.iloc[-1] / c.iloc[-121] - 1),
            "vol120": float(r.tail(120).std() * np.sqrt(244)),
            "to120": float(g["turnover_rate"].tail(120).mean()),
            "to20": float(g["turnover_rate"].tail(20).mean()),
            "adv20": float(g["amount"].tail(20).mean()),
            "cum_to": float(seg["turnover_rate"].sum()),
            "dist_hi250": float(c.iloc[-1] / tail250.max() - 1),
            "dd3y": float(c.iloc[-1] / c.max() - 1),
        }
        chip = chip_state(
            c.to_numpy(float), g["high"].to_numpy(float), g["low"].to_numpy(float),
            g["volume"].to_numpy(float), g["turnover_rate"].to_numpy(float),
            np.array([n - 1]),
        )
        row.update({
            "os": float(chip["os"][0]), "fe": float(chip["fe"][0]),
            "profit": float(chip["profit"][0]), "cost_gap": float(chip["cost_gap"][0]),
        })
        rows.append(row)
    return pd.DataFrame(rows)


def main() -> None:
    raw = load()
    f = build(raw)
    prog = pd.read_parquet(ROOT / "data" / "stock_state_progress.parquet")
    f = f.merge(prog[["symbol", "state", "gap_pp", "since", "name", "ind"]], on="symbol", how="left")
    inst = pd.read_parquet(ROOT / "data" / "instruments" / "instruments.parquet")[["symbol", "float_shares"]]
    f = f.merge(inst, on="symbol", how="left")
    f["code"] = f["symbol"].str.split(".").str[0]
    f["board"] = np.where(f["code"].str.startswith(MAIN), "主板", "其他")
    f["st"] = f["name"].fillna("").str.contains("ST|退")
    f["float_mcap_yi"] = f["float_shares"] * f["raw_close"] / 1e8

    pool = (
        (f["board"] == "主板") & (~f["st"]) & (f["adv20"] >= 3e7)
        & f["float_mcap_yi"].between(20, 300)
    )
    core = pool & (f["state"] == "bottom_forming") & (f["range250"] <= 0.26) & (
        f["cum_to"] >= 150
    ) & (f["profit"] >= 0.5) & (f["os"] >= 0.65) & (f["cost_gap"] <= 0.05)
    straight_bottom = pool & (f["state"] == "bottom_forming") & (f["range250"] <= 0.26) & (
        f["profit"] >= 0.4
    ) & (f["os"] >= 0.6) & (f["cost_gap"] <= 0.05)
    straight_top = pool & (f["state"] == "top_forming") & (f["range250"] <= 0.16) & (
        f["profit"] >= 0.6
    ) & (f["os"] >= 0.6) & (f["cost_gap"] <= 0.01)

    cols = ["symbol", "name", "ind", "state", "gap_pp", "since", "raw_close", "range250",
            "range120", "range60", "r60", "r120", "vol120", "to120", "to20", "cum_to",
            "profit", "cost_gap", "os", "fe", "dist_hi250", "dd3y", "float_mcap_yi",
            "adv20"]
    result = {
        "as_of": END,
        "definitions": {
            "range250": "max(close,250)/min(close,250)-1（复权）",
            "range120": "同上，120 日",
            "range60": "同上，60 日",
            "cum_to": "最近 250 日高点至 2026-12-28 的日换手率之和（%）",
            "profit": "现价及以下筹码占比（筹码模型）",
            "os": "现价上方 10% 区间无筹码的净空比例",
            "cost_gap": "成交量加权平均成本/现价−1",
        },
        "previous_version": {"n": 19, "range250_median": 1.075},
        "core": [{k: row[k] for k in cols} for row in f[core][cols].to_dict("records")],
        "straight_bottom": [{k: row[k] for k in cols} for row in f[straight_bottom][cols].to_dict("records")],
        "straight_top": [{k: row[k] for k in cols} for row in f[straight_top][cols].to_dict("records")],
    }
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    plot(raw, f[straight_bottom][cols])
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


def plot(raw: pd.DataFrame, rows: pd.DataFrame) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei"]
    plt.rcParams["axes.unicode_minus"] = False
    fig, axes = plt.subplots(2, 2, figsize=(12, 6))
    for ax, (_, row) in zip(axes.ravel(), rows.iterrows()):
        g = raw[raw["symbol"] == row["symbol"]].sort_values("date").tail(250)
        ax.plot(g["date"], g["close"], lw=1)
        ax.set_title(
            f"{row['name']} 250日箱体 {row['range250']*100:.1f}% · "
            f"profit {row['profit']:.2f} · OS {row['os']:.2f}",
            fontsize=11,
        )
        ax.grid(True, alpha=0.25)
        ax.tick_params(axis="x", labelsize=8)
    plt.tight_layout()
    plt.savefig(ROOT / "reports" / "2026-12-28_主板直线横盘_v2.png", dpi=130)
    plt.close(fig)


if __name__ == "__main__":
    main()
