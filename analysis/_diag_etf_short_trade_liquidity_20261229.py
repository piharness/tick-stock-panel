"""复核「同主题只取 20 日均额最大的 ETF」对短交易信号的影响。

信号集沿用 v2 的 proposed 条件（底部形成 + 高波 + 市场缩量 + 当日跌 1~2%），
退出沿用 5%/5%/20 日（T+1 开盘）。变化只在入场前加一层主题内流动性筛选：
每个信号日、每个主题，只保留 20 日均额最大的那只 ETF。

主题分类使用当前 ETF 名称分类（与 /lifecycle 同步）；历史回测因此带有主题
分类的轻微前视，报告中明确标出。20 日均额用复权日K的 close×volume 计算，
再按最近 20 个交易日求均值（缺失日按 0）；缺失日按 0 是为了与页面最近 20
日成交额口径一致。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analysis"))
sys.path.insert(0, str(ROOT / "backend"))

import _diag_etf_bottom_quick_trade_20261228 as B
import _diag_etf_exit_opt_20261228 as E

OUT = ROOT / "data" / ".scratch" / "etf_short_trade_liquidity_20261229.json"


def _theme_map() -> pd.DataFrame:
    meta = B.EL._classify().with_columns(
        pl.col("name").map_elements(B.EL.theme_of, return_dtype=pl.String).alias("theme")
    )
    return meta.select(["symbol", "theme"]).to_pandas()


def _amount20(asof: str, symbols: list[str]) -> pd.DataFrame:
    """每个事件标的的 20 日均额（最近 20 个交易日，缺失按 0）。"""
    adj = (
        B.load_adjusted(B.DATA)
        .filter(pl.col("date") <= asof)
        .filter((pl.col("close") > 0) & (pl.col("volume") > 0))
        .unique(subset=["symbol", "date"], keep="last")
        .sort(["symbol", "date"])
        .with_columns((pl.col("close") * pl.col("volume")).alias("amount"))
    )
    dates = sorted(adj.select("date").unique().get_column("date").to_list())
    amount = adj.filter(pl.col("symbol").is_in(symbols)).select(["symbol", "date", "amount"])
    grid = pl.DataFrame({"symbol": symbols}).join(pl.DataFrame({"date": dates}), how="cross")
    return (
        grid.join(amount, on=["symbol", "date"], how="left")
        .with_columns(pl.col("amount").fill_null(0.0))
        .sort(["symbol", "date"])
        .with_columns(
            (pl.col("amount").rolling_sum(20, min_samples=20).over("symbol") / 20.0).alias("amt20")
        )
        .select(["symbol", "date", "amt20"])
        .to_pandas()
    )


def _select_current(candidates: pd.DataFrame) -> pd.DataFrame:
    cur = candidates.copy()
    cur = cur.sort_values(["theme", "amt20", "symbol"], ascending=[True, False, True])
    return cur.groupby("theme", as_index=False).head(1).reset_index(drop=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="ETF 短交易主题内流动性筛选复核")
    ap.add_argument("--asof", default="2026-12-28")
    args = ap.parse_args()
    asof = args.asof

    panel = E._load_panel(asof)
    events = E._events(panel)
    _, arrs = E._paths(events, asof)
    net_t1, _, _ = E._simulate(events, arrs, "next_open", 0.05, -0.05, 20, None)
    net_close, _, _ = E._simulate(events, arrs, "close", 0.05, -0.05, 20, None)

    meta = _theme_map()
    amount = _amount20(asof, events["symbol"].unique().tolist())
    data = events.merge(meta, on="symbol", how="left").merge(
        amount, on=["symbol", "date"], how="left"
    )
    if data["theme"].isna().any() or data["amt20"].isna().any():
        raise SystemExit("主题或 20 日均额缺失")

    month_idx = pd.factorize(data["month"], sort=True)[0]
    n_months = int(month_idx.max()) + 1
    all_mask = data["in_proposed"].to_numpy(bool)
    all_stats = E._stats(net_t1, data, all_mask, month_idx, n_months)
    if all_stats["n"] != 1237 or abs(all_stats["mean_bp"] - 98.6) > 0.2:
        raise SystemExit(f"proposed 回归失败：{all_stats}")

    candidates = data[data["in_proposed"] & data["theme"].notna()].copy()
    candidates = candidates.sort_values(
        ["date", "theme", "amt20", "symbol"], ascending=[True, True, False, True]
    )
    selected = candidates.groupby(["date", "theme"], as_index=False).head(1)
    if selected.duplicated(["date", "theme"]).any():
        raise SystemExit("同一天同主题出现多个选中")
    selected_idx = selected.index.to_numpy()
    selected_mask = np.zeros(len(data), dtype=bool)
    selected_mask[selected_idx] = True

    t1_stats = E._stats(net_t1, data, selected_mask, month_idx, n_months)
    close_stats = E._stats(net_close, data, selected_mask, month_idx, n_months)
    cur = _select_current(candidates[candidates["date"] == asof])
    cur_all = candidates[candidates["date"] == asof].copy()
    cur_all["selected"] = cur_all["symbol"].isin(cur["symbol"])
    cur_all = cur_all.sort_values(["theme", "amt20"], ascending=[True, False])

    result = {
        "as_of": asof,
        "selection": "same_theme_max_amt20",
        "universe": "proposed signals; theme from current ETF name classification",
        "amount": "20 trading-day mean of adjusted close × adjusted volume; missing day = 0",
        "cost_rt": float(B.COST_RT),
        "exit": {"tp": 0.05, "sl": -0.05, "max_days": 20},
        "all_proposed": all_stats,
        "selected": {
            "signals": int(selected.shape[0]),
            "t1_open_stats": t1_stats,
            "t_close_stats": close_stats,
            "yearly_t1": E._yearly(net_t1, data, selected_mask),
        },
        "current_candidates": [
            {
                "symbol": str(r.symbol),
                "name": str(r.name),
                "theme": str(r.theme),
                "amt20": float(r.amt20),
                "selected": bool(r.selected),
            }
            for r in cur_all.itertuples(index=False)
        ],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()

