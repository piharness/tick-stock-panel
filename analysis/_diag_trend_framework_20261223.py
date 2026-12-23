"""趋势交易框架（突破/回踩/分批止盈）的本地点时回测。

用户框架要点（口语版 → 可执行近似）：
  选股：成交额 ≥ 1 亿；收盘 > MA60 且 MA60 向上；前 20 日振幅 ≤ 15%（平台）；
        排除 ST、上市不足 60 日、一字涨停；最好有真实催化（无法回测，不建模）。
  买点 A：T 日开盘跳空高于平台高点 0.2%~5%，量 ≥ 20 日均量 1.2 倍；
          先买 1/3；跌破平台高点停手。
  买点 B：突破后 2~5 日回踩不破平台高点/MA20，缩量后放量收回突破日高点，再买 1/3。
  加仓：浮盈且趋势继续（收盘 > 入场价 3%、MA5 向上），最多加到 2/3。
  止损：入场价 -8%（基准）或收盘跌破 MA60，哪个先到按哪个；单笔风险 ≤ 总资金 1%。
  卖点：+10% 卖 1/3、+20% 再卖 1/3；剩余收盘跌破 MA20 减半、跌破 MA60 清仓；
        10 个交易日内没有 >5% 进展离场。
  仓位：最多 5 只；单只风险倒推（1% / 8% = 12.5% 资金）；总仓位 ≤ 70%；
        大盘（上证）在 MA200 之上才做，走坏空仓；现金为仓位。

明确的近似与边界（报告会复述）：
  - 日线 + 收盘/开盘价撮合；T+1 不能当日卖；涨跌停一字/封板用原始价按板规则判定。
  - 价格特征用「原始价 + 完整除权因子」重建的前复权序列；不复用 enriched.close 跨日比值。
  - 回测从 2015-01-01 起（此前 ST 历史覆盖不足）；2014-06 起预热。
  - 真实催化、公告、题材无法由日线表达，未建模。
  - ST 用 data/_st_hist 的点时历史，覆盖结束后用当前名称兜底。
  - 数据面板本身是存续票（幸存者偏差），结果偏乐观。
"""
from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = DATA / ".scratch" / "trend_framework"
OUT.mkdir(parents=True, exist_ok=True)

SIM_START = "2015-01-01"
LOAD_START = "2014-06-01"
END = "2026-12-23"

# execution assumptions
BUY_FEE = 0.0005          # 佣金 + 滑点（单边）
SELL_FEE = 0.0010         # 佣金 + 印花税 + 滑点（单边）
INITIAL_CASH = 1_000_000.0
MAX_POSITIONS = 5
MAX_GROSS = 0.70
MAX_SINGLE = 0.30
RISK_PER_TRADE = 0.01
STOP_PCT = 0.08
ENTRY_TRANCHES = 3.0
MAX_TRANCHES = 2.0


def exchange_round(x: pl.Expr, decimals: int = 2) -> pl.Expr:
    f = 10 ** decimals
    return (x * f + 0.5).floor() / f


def load_index(symbol: str = "000001.SH") -> pl.DataFrame:
    idx = (
        pl.scan_parquet(
            str(DATA / "kline_index_daily" / "date=*" / "part.parquet"),
            extra_columns="ignore",
        )
        .filter(pl.col("symbol") == symbol)
        .select(["date", "close"])
        .collect()
        .sort("date")
    )
    idx = idx.with_columns(
        pl.col("close").rolling_mean(200).alias("idx_ma200"),
        pl.col("close").shift(1).alias("idx_prev"),
    )
    idx = idx.with_columns(
        (pl.col("close") > pl.col("idx_ma200")).cast(pl.Int8).alias("index_above_ma200"),
        (pl.col("close") / pl.col("idx_prev") - 1).alias("index_ret"),
    )
    return idx


def build_panel(verbose: bool = True) -> tuple[pl.DataFrame, dict[str, Any]]:
    lf = pl.scan_parquet(
        str(DATA / "kline_daily_enriched" / "date=*" / "part.parquet"),
        extra_columns="ignore",
    )
    df = (
        lf.filter(
            (pl.col("date") >= pl.date(2014, 6, 1)) & (pl.col("date") <= pl.date(2026, 12, 23))
        )
        .select(
            "symbol", "date", "open", "high", "low", "close", "raw_close",
            "raw_high", "raw_low", "volume", "amount", "turnover_rate", "change_pct",
        )
        .collect()
    )
    if verbose:
        print("loaded", df.shape, df["date"].min(), df["date"].max(), df["symbol"].n_unique())

    # raw open: 同日复权比例对 OHLC 一致；enriched 无 raw_open
    df = df.with_columns(
        (pl.col("open") / pl.col("close") * pl.col("raw_close")).alias("raw_open")
    )

    # ---- 完整除权因子 → 统一前复权序列 ----
    af = (
        pl.read_parquet(DATA / "adj_factor" / "all.parquet")
        .select(["symbol", "trade_date", "ex_factor", "prev_close"])
        .filter(pl.col("ex_factor") > 0)
        .unique(subset=["symbol", "trade_date"], keep="last")
        .sort(["symbol", "trade_date"])
    )
    af_cum = af.with_columns(
        pl.col("ex_factor").cum_prod().over("symbol").alias("cum_factor")
    )
    total = af_cum.group_by("symbol").agg(pl.col("cum_factor").last().alias("total_factor"))
    # Polars join_asof：按 symbol 分组、日期向后取最近的累计因子
    df = df.sort(["symbol", "date"]).join_asof(
        af_cum.select(["symbol", pl.col("trade_date").alias("ev_date"), "cum_factor"]).sort(["symbol", "ev_date"]),
        left_on="date", right_on="ev_date", by="symbol", strategy="backward",
    ).join(total, on="symbol", how="left")
    ratio = pl.col("cum_factor").fill_null(1.0) / pl.col("total_factor").fill_null(1.0)
    df = df.with_columns(
        (pl.col("raw_open") * ratio).alias("open"),
        (pl.col("raw_high") * ratio).alias("high"),
        (pl.col("raw_low") * ratio).alias("low"),
        (pl.col("raw_close") * ratio).alias("close"),
    )

    # 除权日参考价（交易所前收盘）：prev_close / ex_factor
    ev = af.with_columns(
        pl.col("trade_date").alias("date"),
        pl.col("ex_factor").alias("ev_factor"),
        pl.col("prev_close").alias("ev_prev_close"),
    ).select(["symbol", "date", "ev_factor", "ev_prev_close"])
    df = df.join(ev, on=["symbol", "date"], how="left")

    # ---- ST（点时历史；覆盖外/之前用当前名称兜底） ----
    st = (
        pl.read_parquet(DATA / "_st_hist" / "st_days.parquet")
        .select(["symbol", "date"])
        .with_columns(pl.lit(1).cast(pl.Int8).alias("_st_hist"))
    )
    st_max = st["date"].max()
    st_min = st["date"].min()
    ins = (
        pl.read_parquet(DATA / "instruments" / "instruments.parquet")
        .select(["symbol", "name"])
        .with_columns(pl.col("name").str.contains("ST").cast(pl.Int8).alias("_st_now"))
    )
    df = df.join(st, on=["symbol", "date"], how="left").join(ins, on="symbol", how="left")
    df = df.with_columns(
        (
            (pl.col("_st_hist").fill_null(0) == 1)
            | (
                ((pl.col("date") < st_min) | (pl.col("date") > st_max))
                & (pl.col("_st_now").fill_null(0) == 1)
            )
        ).cast(pl.Int8).alias("is_st")
    ).drop(["_st_hist", "_st_now", "name"])

    # ---- 板规则 ----
    df = df.with_columns(
        pl.when(pl.col("symbol").str.contains(r"^(300|301|688|689)"))
        .then(0.20)
        .when(pl.col("symbol").str.contains(r"^(4|8|92)"))
        .then(0.30)
        .otherwise(0.10)
        .alias("limit_pct"),
        pl.col("symbol").str.contains(r"^(4|8|92)").alias("is_bse"),
        pl.col("raw_close").shift(1).over("symbol").alias("prev_raw_close"),
    )
    ref = (
        pl.when(pl.col("ev_factor").is_not_null())
        .then(pl.col("ev_prev_close") / pl.col("ev_factor"))
        .otherwise(pl.col("prev_raw_close"))
    )
    df = df.with_columns(
        exchange_round(ref * (1 + pl.col("limit_pct"))).alias("limit_up"),
        exchange_round(ref * (1 - pl.col("limit_pct"))).alias("limit_down"),
    )
    df = df.with_columns(
        (
            (pl.col("raw_open") >= pl.col("limit_up") - 0.005)
            & (pl.col("raw_low") >= pl.col("limit_up") - 0.005)
        ).cast(pl.Int8).alias("one_word_up"),
        (
            (pl.col("raw_open") <= pl.col("limit_down") + 0.005)
            & (pl.col("raw_high") <= pl.col("limit_down") + 0.005)
        ).cast(pl.Int8).alias("one_word_down"),
        (pl.col("raw_close") >= pl.col("limit_up") - 0.005).cast(pl.Int8).alias("close_limit_up"),
        (pl.col("raw_close") <= pl.col("limit_down") + 0.005).cast(pl.Int8).alias("close_limit_down"),
    )

    # ---- 指标（统一前复权价） ----
    df = df.sort(["symbol", "date"]).with_columns(
        pl.col("date").cum_count().over("symbol").alias("k"),
        pl.col("close").rolling_mean(5).over("symbol").alias("ma5"),
        pl.col("close").rolling_mean(20).over("symbol").alias("ma20"),
        pl.col("close").rolling_mean(60).over("symbol").alias("ma60"),
        pl.col("high").rolling_max(20).shift(1).over("symbol").alias("platform_high"),
        pl.col("low").rolling_min(20).shift(1).over("symbol").alias("platform_low"),
        pl.col("volume").rolling_mean(20).shift(1).over("symbol").alias("vol_ma20_prev"),
        pl.col("amount").rolling_mean(20).shift(1).over("symbol").alias("amount_ma20_prev"),
        pl.col("close").shift(1).over("symbol").alias("prev_close"),
    )
    df = df.with_columns(
        (pl.col("platform_high") - pl.col("platform_low")).truediv(pl.col("platform_low")).alias("platform_range"),
        (pl.col("open") / pl.col("platform_high") - 1).alias("gap_platform"),
        (pl.col("open") / pl.col("prev_close") - 1).alias("gap_prev_close"),
        (pl.col("volume") / pl.col("vol_ma20_prev")).alias("vol_ratio"),
        (pl.col("ma60") / pl.col("ma60").shift(5).over("symbol") - 1).alias("ma60_slope5"),
        (pl.col("ma5") / pl.col("ma5").shift(1).over("symbol") - 1).alias("ma5_slope1"),
    )

    # ---- 全局交易日序号 + 大盘过滤 ----
    idx = load_index()
    dates = idx.select("date").with_columns(pl.int_range(0, pl.len()).cast(pl.Int64).alias("date_rank"))
    df = df.join(dates, on="date", how="left").join(
        idx.select(["date", "index_above_ma200", "idx_ma200"]), on="date", how="left"
    )

    # ---- 基础池 ----
    df = df.with_columns(
        (
            (pl.col("k") >= 60)
            & (pl.col("is_st") == 0)
            & (pl.col("is_bse") == False)
            & (pl.col("amount") >= 1e8)
            & (pl.col("raw_close") >= 2.0)
            & (pl.col("amount") > 0)
        ).cast(pl.Int8).alias("basic_ok")
    )

    # ---- 信号 A（T 日收盘可知） ----
    _sig_base = (
        (pl.col("basic_ok") == 1)
        & (pl.col("close") > pl.col("ma60"))
        & (pl.col("ma60_slope5") > 0)
        & (pl.col("platform_range") <= 0.15)
        & (pl.col("gap_platform") >= 0.002)
        & (pl.col("gap_platform") <= 0.05)
        & (pl.col("gap_prev_close") <= 0.07)
        & (pl.col("vol_ratio") >= 1.2)
        & (pl.col("one_word_up") == 0)
    )
    df = df.with_columns(
        _sig_base.cast(pl.Int8).alias("signal_no_market"),
        (_sig_base & (pl.col("index_above_ma200") == 1)).cast(pl.Int8).alias("signal"),
    )

    # 次日开盘入场是否仍满足：平台上方、跳空不追高、非一字、下一交易日
    df = df.with_columns(
        pl.col("open").shift(-1).over("symbol").alias("next_open"),
        pl.col("date").shift(-1).over("symbol").alias("next_date"),
        pl.col("date_rank").shift(-1).over("symbol").alias("next_rank"),
        pl.col("one_word_up").shift(-1).over("symbol").alias("next_one_word_up"),
    )
    next_gap = pl.col("next_open") / pl.col("close") - 1
    df = df.with_columns(
        (
            (pl.col("next_rank") == pl.col("date_rank") + 1)
            & (next_gap <= 0.07)
            & (pl.col("next_one_word_up") == 0)
            & (pl.col("next_open") >= pl.col("platform_high") * 1.002)
            & (pl.col("next_open") <= pl.col("platform_high") * 1.05)
        ).cast(pl.Int8).alias("entry_next_ok"),
        # 收盘入场：不买在涨停收盘（排队买不到）
        (
            (pl.col("close") >= pl.col("platform_high") * 1.002)
            & (pl.col("close_limit_up") == 0)
        ).cast(pl.Int8).alias("entry_close_ok"),
    )

    # 前向收益（事件层用）
    df = df.with_columns(
        (pl.col("close").shift(-20).over("symbol") / pl.col("close") - 1).alias("fwd20_close"),
        (pl.col("open").shift(-21).over("symbol") / pl.col("open").shift(-1).over("symbol") - 1).alias("fwd20_open"),
        (pl.col("close").shift(-10).over("symbol") / pl.col("close") - 1).alias("fwd10_close"),
        (pl.col("close").shift(-40).over("symbol") / pl.col("close") - 1).alias("fwd40_close"),
        (pl.col("close").shift(-60).over("symbol") / pl.col("close") - 1).alias("fwd60_close"),
    ).join(
        idx.select(["date", "index_ret"]).with_columns(
            (pl.col("index_ret").rolling_sum(20).shift(-19)).alias("idx_fwd20")
        ).select(["date", "idx_fwd20"]),
        on="date", how="left",
    )

    if verbose:
        s = df.filter(pl.col("signal") == 1)
        print("signal count", s.height, "dates", s["date"].n_unique(), "symbols", s["symbol"].n_unique())
        print("by year", s.group_by(pl.col("date").dt.year().alias("year")).len().sort("year").to_dicts())
        print("basic_ok", int(df["basic_ok"].sum()), "st", int(df["is_st"].sum()))
    meta = {
        "rows": df.height,
        "symbols": df["symbol"].n_unique(),
        "dates": df["date"].n_unique(),
        "start": str(df["date"].min()),
        "end": str(df["date"].max()),
        "signals": int(df["signal"].sum()),
        "signal_days": df.filter(pl.col("signal") == 1)["date"].n_unique(),
    }
    return df, meta


def _metrics(equity: np.ndarray, dates: list, benchmark: dict[str, np.ndarray] | None = None) -> dict:
    eq = np.asarray(equity, dtype=float)
    ret = np.diff(eq) / eq[:-1]
    n = len(eq)
    total = eq[-1] / eq[0] - 1
    years = n / 252.0
    cagr = (eq[-1] / eq[0]) ** (1 / years) - 1 if years > 0 else float("nan")
    dd = eq / np.maximum.accumulate(eq) - 1
    sharpe = float(np.mean(ret) / np.std(ret) * math.sqrt(252)) if np.std(ret) > 0 else 0.0
    # calendar year returns
    yr = {}
    years_arr = np.array([d.year for d in dates])
    for y in sorted(set(years_arr)):
        mask = years_arr == y
        idxs = np.flatnonzero(mask)
        if len(idxs) == 0:
            continue
        start_i = idxs[0] - 1 if idxs[0] > 0 else 0
        end_i = idxs[-1]
        yr[int(y)] = round(float(eq[end_i] / eq[start_i] - 1), 6)
    out = {
        "total_return": round(float(total), 6),
        "cagr": round(float(cagr), 6),
        "max_drawdown": round(float(dd.min()), 6),
        "sharpe": round(float(sharpe), 3),
        "vol": round(float(np.std(ret) * math.sqrt(252)), 6),
        "years": round(float(years), 2),
        "yearly": yr,
    }
    if benchmark is not None:
        out["benchmark"] = benchmark
    return out


def _event_stats(df: pl.DataFrame, signal_col: str, entry_col: str, fwd_col: str) -> dict:
    """事件层：按事件加权 + 按交易日聚类两种 t。"""
    e = (
        df.filter((pl.col("signal") == 1) & (pl.col(entry_col) == 1) & (pl.col("date") >= pl.date(2015, 1, 1)))
        if signal_col == "signal"
        else df.filter((pl.col(signal_col) == 1) & (pl.col(entry_col) == 1) & (pl.col("date") >= pl.date(2015, 1, 1)))
    ).with_columns((pl.col(fwd_col) - pl.col("idx_fwd20")).alias("ex"))
    if e.height == 0:
        return {"events": 0}
    daily = e.group_by("date").agg(pl.col("ex").mean().alias("ex"), pl.len().alias("n")).sort("date")
    def _t(series):
        a = series.drop_nulls().to_numpy()
        if len(a) < 2 or a.std() == 0:
            return None
        return float(a.mean() / a.std() * math.sqrt(len(a)))
    return {
        "events": int(e.height),
        "days": int(daily.height),
        "mean_abs_20d": round(float(e[fwd_col].mean()), 5),
        "median_abs_20d": round(float(e[fwd_col].median()), 5),
        "win_rate_20d": round(float((e[fwd_col] > 0).mean()), 4),
        "mean_excess_20d_event": round(float(e["ex"].mean()), 5),
        "t_excess_event": round(_t(e["ex"]) or 0.0, 3),
        "mean_excess_20d_day": round(float(daily["ex"].mean()), 5),
        "t_excess_day": round(_t(daily["ex"]) or 0.0, 3),
        "yearly": {
            str(int(y)): round(float(v), 5)
            for y, v in zip(
                e.group_by(pl.col("date").dt.year().alias("y")).agg(pl.col("ex").mean().alias("ex")).sort("y")["y"].to_list(),
                e.group_by(pl.col("date").dt.year().alias("y")).agg(pl.col("ex").mean().alias("ex")).sort("y")["ex"].to_list(),
            )
        },
    }


def b_event_study(df: pl.DataFrame) -> dict:
    """简化 B：A 突破后 2~5 日缩量回踩守住平台/MA20，随后另一个交易日放量收回突破日高点。"""
    d = df.sort(["symbol", "date"])
    syms = d["symbol"].to_numpy()
    dates = d["date"].to_numpy()
    ranks = d["date_rank"].to_numpy()
    lo = d["low"].to_numpy()
    hi = d["high"].to_numpy()
    close = d["close"].to_numpy()
    vol = d["volume"].to_numpy()
    volma = d["vol_ma20_prev"].to_numpy()
    ma20 = d["ma20"].to_numpy()
    plat = d["platform_high"].to_numpy()
    above = d["index_above_ma200"].to_numpy()
    bounds: dict[str, tuple[int, int]] = {}
    start = 0
    for i in range(1, len(syms) + 1):
        if i == len(syms) or syms[i] != syms[start]:
            bounds[str(syms[start])] = (start, i)
            start = i
    idxmap = {(str(syms[i]), str(dates[i])): i for i in range(len(syms))}
    a = d.filter((pl.col("signal") == 1) & (pl.col("date") >= pl.date(2015, 1, 1)))
    events: list[tuple[str, str]] = []
    for r in a.iter_rows(named=True):
        i = idxmap[(r["symbol"], str(r["date"]))]
        start_i, end_i = bounds[r["symbol"]]
        breakout_vol = vol[i]
        breakout_high = hi[i]
        ph = plat[i]
        pullback_dr = None
        for j in range(i + 1, min(i + 8, end_i)):
            dr = int(ranks[j]) - int(ranks[i])
            if dr > 7:
                break
            if lo[j] < ph or lo[j] < ma20[j]:
                break
            if 2 <= dr <= 5 and vol[j] <= 0.8 * breakout_vol and pullback_dr is None:
                pullback_dr = dr
            if (
                pullback_dr is not None
                and dr > pullback_dr
                and close[j] > breakout_high
                and vol[j] >= 1.2 * volma[j]
            ):
                if above[j] == 1:
                    events.append((r["symbol"], str(dates[j])))
                break
    if not events:
        return {"events": 0}
    e_df = pl.DataFrame(
        {"symbol": [x[0] for x in events], "date": [x[1] for x in events]}
    ).with_columns(pl.col("date").str.to_date())
    j = e_df.join(d.select(["symbol", "date", "fwd20_close", "idx_fwd20"]), on=["symbol", "date"], how="left")
    j = j.with_columns((pl.col("fwd20_close") - pl.col("idx_fwd20")).alias("ex"))
    daily = j.group_by("date").agg(pl.col("ex").mean().alias("ex")).sort("date")
    def _t(series):
        a = series.drop_nulls().to_numpy()
        if len(a) < 2 or a.std() == 0:
            return 0.0
        return float(a.mean() / a.std() * math.sqrt(len(a)))
    return {
        "events": int(j.height),
        "days": int(daily.height),
        "mean_abs_20d": round(float(j["fwd20_close"].mean()), 5),
        "median_abs_20d": round(float(j["fwd20_close"].median()), 5),
        "win_rate_20d": round(float((j["fwd20_close"] > 0).mean()), 4),
        "mean_excess_20d_event": round(float(j["ex"].mean()), 5),
        "t_excess_event": round(_t(j["ex"]), 3),
        "mean_excess_20d_day": round(float(daily["ex"].mean()), 5),
        "t_excess_day": round(_t(daily["ex"]), 3),
    }


@dataclass
class Lot:
    di: int
    shares: float


@dataclass
class Position:
    symbol: str
    entry_di: int
    entry_date: Any
    entry_price: float
    stop_price: float
    target_value: float
    platform_high: float
    max_fraction: float = 2.0 / 3.0
    shares: float = 0.0
    lots: list[Lot] = field(default_factory=list)
    buy_amount: float = 0.0
    sell_amount: float = 0.0
    fees: float = 0.0
    add_done: bool = False
    partial10: bool = False
    partial20: bool = False
    ma20_reduced: bool = False
    max_high: float = 0.0
    last_price: float = 0.0
    reasons: list[str] = field(default_factory=list)
    exited_di: int | None = None or -1
    stopped: bool = False

    def sellable(self, di: int) -> float:
        return sum(l.shares for l in self.lots if l.di < di)

    def total_shares(self) -> float:
        return sum(l.shares for l in self.lots)


def run_backtest(
    df: pl.DataFrame,
    *,
    entry_mode: str = "close",
    market_filter: bool = True,
    market_exit: bool = True,
    stop_pct: float = STOP_PCT,
    max_positions: int = MAX_POSITIONS,
    max_single: float = MAX_SINGLE,
    max_gross: float = MAX_GROSS,
    risk_per_trade: float = RISK_PER_TRADE,
    use_platform_add: bool = True,
    initial_fraction: float = 1.0 / ENTRY_TRANCHES,
    max_fraction: float = MAX_TRANCHES / ENTRY_TRANCHES,
    intraday_stop: bool = True,
    time_stop_days: int | None = 10,
    partial_profit: bool = True,
    ma20_trail: bool = True,
    verbose: bool = False,
) -> dict:
    """Entry_mode: close (T 收盘) / next_open (T+1 开盘)."""
    start_date = pl.date(2015, 1, 1)
    d = df.filter(pl.col("date") >= start_date).sort(["date", "symbol"])
    # keep already sorted; needed columns only
    cols = [
        "date", "symbol", "open", "high", "low", "close", "amount", "raw_close",
        "ma5", "ma20", "ma60", "ma5_slope1", "ma60_slope5", "platform_high",
        "one_word_up", "one_word_down", "close_limit_up", "close_limit_down",
        "signal", "signal_no_market", "entry_next_ok", "entry_close_ok", "gap_platform",
        "index_above_ma200", "date_rank", "current", "prev_close",
        "change_pct", "basic_ok",
    ]
    # fallback: only existing columns
    cols = [c for c in cols if c in d.columns]
    d = d.select(cols)
    dates = d["date"].unique(maintain_order=True).to_list()
    dates = sorted(dates)
    date_to_idx = {x: i for i, x in enumerate(dates)}
    signal_col = "signal" if market_filter else "signal_no_market"
    # arrays
    syms = d["symbol"].to_numpy()
    date_idx = np.array([date_to_idx[x] for x in d["date"].to_list()], dtype=np.int64)
    starts = np.r_[0, np.flatnonzero(np.diff(date_idx)) + 1, len(date_idx)]
    # ensure sorted symbols within day
    # d is sorted by date,symbol; searchsorted works
    a = {c: d[c].to_numpy() for c in cols if c not in ("date", "symbol")}
    # signal rows by day for next_open mode
    signals_by_day: dict[int, list[dict]] = {}
    if entry_mode == "next_open":
        sig = d.filter(pl.col(signal_col) == 1).select([
            "symbol", "date", "platform_high", "amount", "entry_next_ok", "date_rank"
        ])
        for r in sig.iter_rows(named=True):
            di = date_to_idx[r["date"]]
            signals_by_day.setdefault(di, []).append({
                "symbol": r["symbol"], "platform_high": float(r["platform_high"]),
                "amount": float(r["amount"]), "entry_next_ok": int(r["entry_next_ok"] or 0),
                "signal_di": di,
            })

    positions: dict[str, Position] = {}
    cash = INITIAL_CASH
    equity_curve = []
    cash_curve = []
    gross_curve = []
    pos_count = []
    pending_sells: dict[str, dict] = {}
    pending_buys: list[dict] = []
    pending_adds: list[dict] = []
    trades: list[dict] = []
    daily_returns = []

    def row_idx(di: int, symbol: str) -> int | None:
        lo, hi = starts[di], starts[di + 1]
        j = np.searchsorted(syms[lo:hi], symbol)
        if j >= hi - lo:
            return None
        k = lo + j
        if syms[k] != symbol:
            return None
        return k

    def equity_at(di: int, price_col: str = "close") -> float:
        eq = cash
        for pos in positions.values():
            k = row_idx(di, pos.symbol)
            if k is not None and price_col in a and not np.isnan(float(a[price_col][k])):
                px = float(a[price_col][k])
            else:
                px = pos.last_price
            eq += pos.total_shares() * px
        return eq

    def finish_trade(pos: Position, di: int, px: float, reason: str):
        if pos.symbol in positions and positions[pos.symbol] is pos:
            # remaining shares (should be 0) marked to market
            remaining = pos.total_shares()
            if remaining > 0:
                pos.sell_amount += remaining * px
                pos.last_price = px
        pnl = pos.sell_amount - pos.buy_amount - pos.fees
        cost = pos.buy_amount + pos.fees
        trades.append({
            "symbol": pos.symbol,
            "entry_date": str(pos.entry_date),
            "exit_date": str(dates[di]),
            "entry_price": pos.entry_price,
            "buy_amount": pos.buy_amount,
            "sell_amount": pos.sell_amount,
            "fees": pos.fees,
            "pnl": pnl,
            "return": pnl / cost if cost > 0 else float("nan"),
            "holding_days": di - pos.entry_di,
            "reason": reason,
            "add_done": pos.add_done,
            "partial10": pos.partial10,
            "partial20": pos.partial20,
        })

    def sell_shares(pos: Position, di: int, price: float, shares: float, reason: str):
        nonlocal cash
        # only sell lots with di_lot < di
        remaining = shares
        for lot in pos.lots:
            if remaining <= 1e-12:
                break
            if lot.di >= di:
                continue
            q = min(lot.shares, remaining)
            if q <= 0:
                continue
            lot.shares -= q
            remaining -= q
        sold = shares - remaining
        if sold <= 0:
            return 0.0
        pos.lots = [l for l in pos.lots if l.shares > 1e-12]
        pos.shares = pos.total_shares()
        proceeds = sold * price * (1 - SELL_FEE)
        fee = sold * price * SELL_FEE
        cash += proceeds
        pos.sell_amount += sold * price
        pos.fees += fee
        pos.reasons.append(reason)
        return sold

    for di in range(len(dates)):
        lo, hi = starts[di], starts[di + 1]
        day_syms = syms[lo:hi]
        today = dates[di]
        # 1) pending sells at open
        for sym in list(pending_sells.keys()):
            order = pending_sells[sym]
            pos = positions.get(sym)
            if pos is None:
                pending_sells.pop(sym, None)
                continue
            k = row_idx(di, sym)
            if k is None:
                continue  # suspended: keep order
            if int(a["one_word_down"][k]) == 1:
                continue  # sealed limit-down: keep order
            price = float(a["open"][k])
            sellable = pos.sellable(di)
            if sellable <= 0:
                continue
            if order["all"]:
                sold = sell_shares(pos, di, price, sellable, order.get("reason", "exit"))
                if sold > 0 and pos.total_shares() <= 1e-12:
                    positions.pop(sym, None)
                    finish_trade(pos, di, price, order.get("reason", "exit"))
                elif sold > 0:
                    # remaining shares are T+1 locked (bought today) → retry next day
                    pending_sells[sym] = order
                else:
                    pending_sells.pop(sym, None)
                if pos.total_shares() <= 1e-12:
                    pending_sells.pop(sym, None)
            else:
                frac = float(order["frac"])
                sold = sell_shares(pos, di, price, sellable * frac, order.get("reason", "partial"))
                if pos.total_shares() <= 1e-12:
                    positions.pop(sym, None)
                    finish_trade(pos, di, price, order.get("reason", "partial"))
                pending_sells.pop(sym, None)
        # 2) pending adds at open
        for order in pending_adds:
            sym = order["symbol"]
            pos = positions.get(sym)
            if pos is None:
                continue
            k = row_idx(di, sym)
            if k is None:
                continue
            if int(a["one_word_up"][k]) == 1:
                continue
            pos_add = order["value"]
            price = float(a["open"][k])
            if price <= 0:
                continue
            slots_ok = len(positions) <= max_positions
            gross = 0.0
            for p in positions.values():
                kp = row_idx(di, p.symbol)
                px = float(a["open"][kp]) if kp is not None else p.last_price
                gross += p.total_shares() * px
            eq = equity_at(di, "open")
            if not slots_ok:
                continue
            new_value = pos_add
            # cap by total 2/3 target and gross
            invested = pos.total_shares() * price
            room = max(0.0, pos.target_value * pos.max_fraction - invested)
            new_value = min(new_value, room)
            new_value = min(new_value, max(0.0, max_gross * eq - gross))
            if new_value < 1000:
                continue
            shares = new_value / price
            cost = shares * price * (1 + BUY_FEE)
            if cost > cash:
                shares = cash / (price * (1 + BUY_FEE))
                cost = shares * price * (1 + BUY_FEE)
            if shares <= 0:
                continue
            cash -= cost
            pos.shares += shares
            pos.lots.append(Lot(di, shares))
            pos.buy_amount += shares * price
            pos.fees += shares * price * BUY_FEE
            pos.add_done = True
        pending_adds = []
        # 3) pending buys at open (next_open mode)
        if entry_mode == "next_open":
            for order in sorted(pending_buys, key=lambda x: -x["amount"]):
                if len(positions) >= max_positions:
                    break
                sym = order["symbol"]
                if sym in positions:
                    continue
                if order.get("entry_next_ok", 0) != 1:
                    continue
                k = row_idx(di, sym)
                if k is None:
                    continue
                if int(a["one_word_up"][k]) == 1:
                    continue
                price = float(a["open"][k])
                if price <= 0:
                    continue
                gap = price / float(a["prev_close"][k]) - 1 if a["prev_close"][k] and float(a["prev_close"][k]) > 0 else 9
                if gap > 0.07:
                    continue
                if price < float(order["platform_high"]) * 1.002 or price > float(order["platform_high"]) * 1.05:
                    continue
                eq = equity_at(di, "open")
                target = min(risk_per_trade * eq / stop_pct, max_single * eq)
                val = target * initial_fraction
                gross = eq - cash
                val = min(val, max_gross * eq - gross)
                if val <= 0:
                    continue
                shares = val / price
                cost = shares * price * (1 + BUY_FEE)
                if cost > cash:
                    shares = max(0.0, cash / (price * (1 + BUY_FEE)))
                    cost = shares * price * (1 + BUY_FEE)
                if shares <= 0:
                    continue
                cash -= cost
                pos = Position(
                    symbol=sym, entry_di=di, entry_date=today, entry_price=price,
                    stop_price=price * (1 - stop_pct), target_value=target,
                    platform_high=float(order["platform_high"]),
                    max_fraction=max_fraction, shares=shares,
                    lots=[Lot(di, shares)], buy_amount=shares * price,
                    fees=shares * price * BUY_FEE, max_high=float(a["high"][k]),
                    last_price=price,
                )
                positions[sym] = pos
            pending_buys = []
        # 4) intraday stop for positions from before today
        if intraday_stop:
            for sym in list(positions.keys()):
                pos = positions[sym]
                if pos.entry_di >= di:
                    continue
                k = row_idx(di, sym)
                if k is None:
                    continue
                low = float(a["low"][k])
                if low > pos.stop_price:
                    continue
                if int(a["one_word_down"][k]) == 1:
                    pending_sells[sym] = {"all": True, "reason": "stop_limit_down"}
                    pos.stopped = True
                    continue
                op = float(a["open"][k])
                if op < pos.stop_price:
                    price = op
                else:
                    price = pos.stop_price
                sellable = pos.sellable(di)
                if sellable <= 0:
                    pending_sells[sym] = {"all": True, "reason": "stop"}
                    pos.stopped = True
                    continue
                sold = sell_shares(pos, di, price, sellable, "stop")
                pos.stopped = True
                if pos.total_shares() <= 1e-12:
                    positions.pop(sym, None)
                    finish_trade(pos, di, price, "stop")
                else:
                    pending_sells[sym] = {"all": True, "reason": "stop"}
        # 5) at close: exits/adds for existing positions
        market_ok = True if not market_filter else bool(int(a["index_above_ma200"][lo]) == 1) if "index_above_ma200" in a else True
        for sym in list(positions.keys()):
            pos = positions[sym]
            k = row_idx(di, sym)
            if k is None:
                continue
            close = float(a["close"][k])
            pos.last_price = close
            pos.max_high = max(pos.max_high, float(a["high"][k]))
            if pos.total_shares() <= 1e-12:
                positions.pop(sym, None)
                finish_trade(pos, di, close, "empty")
                continue
            # do not evaluate exits on the entry day for close-mode entries (T+1)
            if pos.entry_di == di:
                continue
            all_exit = False
            reason = ""
            if market_filter and market_exit and not market_ok:
                all_exit, reason = True, "market"
            if float(a["close"][k]) < float(a["ma60"][k]):
                all_exit, reason = True, "ma60"
            if not intraday_stop and close <= pos.entry_price * (1 - stop_pct):
                all_exit, reason = True, "stop_close"
            if time_stop_days and di - pos.entry_di >= time_stop_days and pos.max_high < pos.entry_price * 1.05:
                all_exit, reason = True, "time10"
            # If stop already flagged, keep it
            if all_exit:
                pending_sells[sym] = {"all": True, "reason": reason}
                continue
            # skip if already pending all
            if sym in pending_sells and pending_sells[sym].get("all"):
                continue
            frac = 0.0
            rlist = []
            if partial_profit and not pos.partial10 and close >= pos.entry_price * 1.10:
                frac += (1 - frac) / 3.0
                pos.partial10 = True
                rlist.append("take10")
            if partial_profit and not pos.partial20 and close >= pos.entry_price * 1.20:
                frac += (1 - frac) / 3.0
                pos.partial20 = True
                rlist.append("take20")
            if ma20_trail and not pos.ma20_reduced and close < float(a["ma20"][k]):
                frac += (1 - frac) / 2.0
                pos.ma20_reduced = True
                rlist.append("ma20")
            if frac > 0:
                pending_sells[sym] = {"all": False, "frac": min(frac, 1.0), "reason": "+".join(rlist)}
                continue
            # add-on: floating profit + trend continues, once, max 2/3
            if (
                use_platform_add
                and not pos.add_done
                and not pos.stopped
                and close >= pos.entry_price * 1.03
                and float(a["ma5_slope1"][k]) > 0
                and close > float(a["ma20"][k])
                and close > pos.platform_high
                and close < pos.entry_price * 1.10
                and market_ok
            ):
                pending_adds.append({
                    "symbol": sym,
                    "value": pos.target_value * (max_fraction - initial_fraction),
                })
        # 6) entry signals at close (close mode)
        if entry_mode == "close":
            if "signal" in a:
                sig_col = a[signal_col]
                sig_idx = np.flatnonzero(
                    (sig_col[lo:hi] == 1) & (a["entry_close_ok"][lo:hi] == 1)
                ) + lo
                # priority: signal-day amount desc
                cand = sorted(sig_idx.tolist(), key=lambda k: -float(a["amount"][k]))
                for k in cand:
                    if len(positions) >= max_positions:
                        break
                    sym = str(syms[k])
                    if sym in positions:
                        continue
                    price = float(a["close"][k])
                    if price <= 0:
                        continue
                    eq = equity_at(di)
                    target = min(risk_per_trade * eq / stop_pct, max_single * eq)
                    val = target * initial_fraction
                    gross = eq - cash
                    val = min(val, max_gross * eq - gross)
                    if val <= 0:
                        continue
                    shares = val / price
                    cost = shares * price * (1 + BUY_FEE)
                    if cost > cash:
                        shares = max(0.0, cash / (price * (1 + BUY_FEE)))
                        cost = shares * price * (1 + BUY_FEE)
                    if shares <= 0:
                        continue
                    cash -= cost
                    pos = Position(
                        symbol=sym, entry_di=di, entry_date=today, entry_price=price,
                        stop_price=price * (1 - stop_pct), target_value=target,
                        platform_high=float(a["platform_high"][k]),
                        max_fraction=max_fraction, shares=shares,
                        lots=[Lot(di, shares)], buy_amount=shares * price,
                        fees=shares * price * BUY_FEE, max_high=float(a["high"][k]),
                        last_price=price,
                    )
                    positions[sym] = pos
        else:
            if di in signals_by_day and market_ok:
                pending_buys = [x for x in signals_by_day[di] if x["entry_next_ok"] == 1]
            else:
                pending_buys = []
        # 7) mark to market
        gross_val = 0.0
        for pos in positions.values():
            k = row_idx(di, pos.symbol)
            px = float(a["close"][k]) if k is not None else pos.last_price
            pos.last_price = px
            gross_val += pos.total_shares() * px
        equity = cash + gross_val
        equity_curve.append(equity)
        cash_curve.append(cash)
        gross_curve.append(gross_val)
        pos_count.append(len(positions))

    # close-open trades
    last_di = len(dates) - 1
    for pos in list(positions.values()):
        eq = equity_curve[-1]
        # mark remaining
        pnl = pos.sell_amount + pos.total_shares() * pos.last_price - pos.buy_amount - pos.fees
        cost = pos.buy_amount + pos.fees
        trades.append({
            "symbol": pos.symbol, "entry_date": str(pos.entry_date),
            "exit_date": str(dates[-1]), "entry_price": pos.entry_price,
            "buy_amount": pos.buy_amount, "sell_amount": pos.sell_amount + pos.total_shares() * pos.last_price,
            "fees": pos.fees, "pnl": pnl, "return": pnl / cost if cost > 0 else float("nan"),
            "holding_days": last_di - pos.entry_di, "reason": "open_end",
            "add_done": pos.add_done, "partial10": pos.partial10, "partial20": pos.partial20,
        })

    eq_arr = np.array(equity_curve)
    # 基准：同区间指数买入持有 / 同 MA200 择时（现金 0 利息，不计交易成本）
    bench_series: dict[str, np.ndarray] = {}
    bench_meta: dict[str, tuple[str, bool]] = {}
    for sym, label in [("000300.SH", "csi300"), ("000905.SH", "csi500"), ("000852.SH", "csi1000")]:
        ix = load_index(sym)
        ix = ix.filter((pl.col("date") >= pl.date(2015, 1, 1)) & (pl.col("date") <= pl.date(2026, 12, 23))).sort("date")
        if ix.height < 300:
            continue
        ix_dates = ix["date"].to_list()
        ix_ret = ix["index_ret"].fill_null(0).to_numpy()
        ix_above = ix["index_above_ma200"].fill_null(0).to_numpy()
        ix_map = {x: i for i, x in enumerate(ix_dates)}
        b, t = 1.0, 1.0
        bh, tm = [], []
        for dt in dates:
            i = ix_map.get(dt)
            if i is None:
                bh.append(b)
                tm.append(t)
                continue
            r = float(ix_ret[i])
            b *= 1 + r
            if i > 0 and ix_above[i - 1] == 1:
                t *= 1 + r
            bh.append(b)
            tm.append(t)
        bench_series[f"{label}_buyhold"] = np.array(bh)
        bench_series[f"{label}_timing_ma200"] = np.array(tm)
        bench_meta[f"{label}_buyhold"] = (sym, False)
        bench_meta[f"{label}_timing_ma200"] = (sym, True)
    bench_metrics = {k: _metrics(v, dates) for k, v in bench_series.items()}
    metrics = _metrics(eq_arr, dates)
    metrics.update({
        "start": str(dates[0]), "end": str(dates[-1]),
        "initial_cash": INITIAL_CASH,
        "final_equity": round(float(eq_arr[-1]), 2),
        "avg_exposure": round(float(np.mean(np.array(gross_curve) / np.maximum(eq_arr, 1e-9))), 3),
        "avg_positions": round(float(np.mean(pos_count)), 2),
        "max_positions_seen": int(max(pos_count)),
        "trades": len(trades),
        "win_rate": round(float(np.mean([t["return"] > 0 for t in trades])), 4) if trades else None,
        "avg_trade_return": round(float(np.mean([t["return"] for t in trades])), 5) if trades else None,
        "median_trade_return": round(float(np.median([t["return"] for t in trades])), 5) if trades else None,
        "avg_holding_days": round(float(np.mean([t["holding_days"] for t in trades])), 2) if trades else None,
        "exit_reasons": {},
        "benchmarks": bench_metrics,
        "final_positions": [
            {"symbol": p.symbol, "shares": p.total_shares(), "last_price": p.last_price,
             "entry_date": str(p.entry_date), "entry_price": p.entry_price,
             "target_value": p.target_value, "add_done": p.add_done}
            for p in positions.values()
        ],
        "params": {
            "entry_mode": entry_mode, "market_filter": market_filter,
            "market_exit": market_exit, "stop_pct": stop_pct,
            "max_positions": max_positions, "max_single": max_single,
            "max_gross": max_gross, "risk_per_trade": risk_per_trade,
            "use_platform_add": use_platform_add,
            "initial_fraction": initial_fraction, "max_fraction": max_fraction,
            "intraday_stop": intraday_stop, "time_stop_days": time_stop_days,
            "partial_profit": partial_profit, "ma20_trail": ma20_trail,
        },
    })
    # exit reason distribution
    from collections import Counter
    rc = Counter()
    for tr in trades:
        for part in str(tr["reason"]).split("+"):
            rc[part] += 1
    metrics["exit_reasons"] = dict(rc)
    metrics["_equity"] = eq_arr.tolist()
    metrics["_dates"] = [str(x) for x in dates]
    metrics["_trades"] = trades
    metrics["_gross"] = gross_curve
    return metrics


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--variants", default="base")
    args = parser.parse_args()
    df, meta = build_panel(verbose=True)
    meta["event_study"] = {
        "a_close": _event_stats(df, "signal", "entry_close_ok", "fwd20_close"),
        "a_next_open": _event_stats(df, "signal", "entry_next_ok", "fwd20_open"),
        "b_pullback": b_event_study(df),
    }
    results = {}
    variants = {
        "base_close": dict(entry_mode="close", market_filter=True, market_exit=True, stop_pct=0.08),
        "next_open": dict(entry_mode="next_open", market_filter=True, market_exit=True, stop_pct=0.08),
        "close_no_market_exit": dict(entry_mode="close", market_filter=True, market_exit=False, stop_pct=0.08),
        "close_no_market_filter": dict(entry_mode="close", market_filter=False, market_exit=False, stop_pct=0.08),
        "close_stop6": dict(entry_mode="close", market_filter=True, market_exit=True, stop_pct=0.06),
        "close_no_add": dict(entry_mode="close", market_filter=True, market_exit=True, stop_pct=0.08, use_platform_add=False),
        "full_size": dict(entry_mode="close", market_filter=True, market_exit=True, stop_pct=0.08,
                          initial_fraction=1.0, max_fraction=1.0, use_platform_add=False),
        "close_stop_close": dict(entry_mode="close", market_filter=True, market_exit=True, stop_pct=0.08,
                                 intraday_stop=False),
        "close_no_time": dict(entry_mode="close", market_filter=True, market_exit=True, stop_pct=0.08,
                              time_stop_days=None),
        "close_no_partials": dict(entry_mode="close", market_filter=True, market_exit=True, stop_pct=0.08,
                                  partial_profit=False, ma20_trail=False),
    }
    if args.variants != "base":
        names = [x.strip() for x in args.variants.split(",") if x.strip()]
        variants = {k: variants[k] for k in names if k in variants}
    for name, kw in variants.items():
        print("running", name, kw, flush=True)
        res = run_backtest(df, **kw)
        print(name, "cagr", res["cagr"], "dd", res["max_drawdown"], "sharpe", res["sharpe"], "trades", res["trades"], flush=True)
        results[name] = res
    meta["results"] = {
        k: {kk: vv for kk, vv in v.items() if not kk.startswith("_")} for k, v in results.items()
    }
    (OUT / "results.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    # save NAVs
    nav = {}
    for name, res in results.items():
        nav[name] = {"dates": res["_dates"], "equity": res["_equity"], "gross": res["_gross"]}
    (OUT / "nav.json").write_text(json.dumps(nav, ensure_ascii=False), encoding="utf-8")
    # trade logs
    for name, res in results.items():
        pl.DataFrame(res["_trades"]).write_csv(OUT / f"trades_{name}.csv")
    print("written", OUT / "results.json")


if __name__ == "__main__":
    main()
