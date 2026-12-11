# -*- coding: utf-8 -*-
"""最近 N 个交易日跌停股的第二日收益统计。

口径：
- 跌停价 = ROUND_HALF_UP(交易所前收盘 × (1 - 限制比例), 2)，与 raw_close 精确比对。
  交易所前收盘：除权日取 adj_factor.prev_close / ex_factor（除权参考价），否则取前一交易日 raw_close。
- 限制比例：北交所 30%、创业板/科创板 20%、主板 10%、主板 ST 5%
- 第二日收益：T+1 收盘 / T 收盘 - 1，用 enriched.change_pct[T+1]（交易所口径，含权）
- 次日开盘卖出：raw_open[T+1] × ex_factor[T+1] / raw_close[T] - 1
"""
from __future__ import annotations

import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

DATES = [
    "2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26",
    "2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03",
    "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10",
    "2026-12-11",
]
WINDOW = DATES[5:15]          # 最近 10 个已收盘交易日 11-27 ~ 12-10
PARTIAL_DAY = "2026-12-11"    # 盘中快照（未收盘）


def round2(x: float) -> float:
    return float(Decimal(str(round(float(x), 4))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def main() -> None:
    con = duckdb.connect()
    files = [str(DATA / "kline_daily_enriched" / f"date={d}" / "part.parquet") for d in DATES]
    src = ",".join(f"'{f}'" for f in files)

    px = con.sql(
        f"""
        SELECT symbol, date, open, high, low, close, raw_close, change_pct, amount, quote_ts
        FROM read_parquet([{src}])
        """
    ).df()
    px["date"] = pd.to_datetime(px["date"]).dt.strftime("%Y-%m-%d")

    adj = con.sql(
        """
        SELECT symbol, trade_date, ex_factor, prev_close, dividend
        FROM read_parquet('data/adj_factor/all.parquet')
        WHERE trade_date >= DATE '2026-11-01'
        """
    ).df()
    adj["trade_date"] = pd.to_datetime(adj["trade_date"]).dt.strftime("%Y-%m-%d")
    adj["pre_close_adj"] = adj["prev_close"] / adj["ex_factor"]

    inst = con.sql(
        "SELECT symbol, name, listing_date, type FROM read_parquet('data/instruments/instruments.parquet')"
    ).df()

    px = px.sort_values(["symbol", "date"]).reset_index(drop=True)
    px["prev_raw"] = px.groupby("symbol")["raw_close"].shift(1)
    px = px.merge(
        adj[["symbol", "trade_date", "pre_close_adj", "ex_factor"]],
        left_on=["symbol", "date"], right_on=["symbol", "trade_date"], how="left",
    ).drop(columns=["trade_date"])
    px["pre_close"] = px["pre_close_adj"].fillna(px["prev_raw"])
    px["ex_f"] = px["ex_factor"].fillna(1.0)
    px = px.merge(inst, on="symbol", how="left")

    # 板上限（2026 年主板 ST 已与主板同为 10%，实测下界 -10.6% 无 5% 档）
    def limit_pct(sym: str, name: str) -> float:
        if sym.endswith(".BJ"):
            return 0.30
        if sym[:3] in ("688", "689"):
            return 0.20
        if sym[:3] in ("300", "301"):
            return 0.20
        return 0.10

    px["limit"] = [limit_pct(s, n) for s, n in zip(px["symbol"], px["name"])]
    px["board"] = np.select(
        [px["symbol"].str.endswith(".BJ"), px["symbol"].str[:3].isin(["688", "689"]),
         px["symbol"].str[:3].isin(["300", "301"]), px["name"].astype(str).str.contains("ST", na=False)],
        ["北交所", "科创板", "创业板", "主板ST"], default="主板",
    )
    px["limit_price"] = [round2(p * (1 - l)) for p, l in zip(px["pre_close"], px["limit"])]
    px["is_ld"] = px["raw_close"] <= px["limit_price"] + 0.001
    px["implied_chg"] = px["raw_close"] / px["pre_close"] - 1

    # 新股：上市不足 15 自然日剔除
    px["ldt"] = pd.to_datetime(px["listing_date"], errors="coerce")
    px["age_days"] = (pd.to_datetime(px["date"]) - px["ldt"]).dt.days
    px["is_new"] = px["age_days"] < 15
    px["is_delist"] = px["name"].astype(str).str.contains("退", na=False)

    # 次日字段
    px = px.sort_values(["symbol", "date"]).reset_index(drop=True)
    g = px.groupby("symbol", sort=False)
    px["prev_is_ld"] = g["is_ld"].shift(1)
    px["next_date"] = g["date"].shift(-1)
    px["next_chg"] = g["change_pct"].shift(-1)
    px["next_oc"] = g["open"].shift(-1) / g["close"].shift(-1)
    px["next_hc"] = g["high"].shift(-1) / g["close"].shift(-1)
    px["next_limit_price"] = g["limit_price"].shift(-1)
    px["next_raw_close"] = g["raw_close"].shift(-1)
    # enriched 无 raw_open，用同分区 open/close 比例从 raw_close 还原
    px["next_raw_open"] = px["next_raw_close"] * px["next_oc"]
    px["next_raw_high"] = px["next_raw_close"] * px["next_hc"]

    ld = px[px["is_ld"] & px["date"].isin(WINDOW)].copy()
    ld["next_in_window"] = ld["next_date"].notna()
    ld["t1_ret"] = ld["next_chg"]
    ld["t1_open_ret"] = ld["next_oc"] * (1 + ld["next_chg"]) - 1
    ld["t1_ld"] = ld["next_raw_close"] <= ld["next_limit_price"] + 0.001
    ld["t1_one_word_ld"] = (
        (ld["next_raw_open"] <= ld["next_limit_price"] + 0.001)
        & (ld["next_raw_high"] <= ld["next_limit_price"] + 0.001)
    )
    # T 日可买入性：用 raw_close 还原 raw_open / raw_high（open、high 为复权价）
    ld["raw_open"] = ld["raw_close"] * ld["open"] / ld["close"]
    ld["raw_high"] = ld["raw_close"] * ld["high"] / ld["close"]
    ld["t_sealed"] = ld["raw_high"] <= ld["limit_price"] + 0.001      # 全天封死（一字）
    ld["t_open_sealed"] = ld["raw_open"] <= ld["limit_price"] + 0.001  # 开盘即跌停
    ld["t_buyable"] = ~ld["t_sealed"]                                  # 盘中有打开

    pd.set_option("display.width", 240)
    pd.set_option("display.max_columns", 40)

    print("=== 每日跌停家数（收盘价=跌停价） ===")
    tot = px[px["is_ld"]].groupby(["date", "board"]).size().unstack(fill_value=0)
    tot["合计"] = tot.sum(axis=1)
    print(tot.to_string())

    print("\n=== 口径核对 ===")
    print("窗口内跌停样本:", len(ld), " 其中退市整理:", int(ld["is_delist"].sum()),
          " 新股:", int(ld["is_new"].sum()))
    chk = ld[~ld["is_delist"] & ~ld["is_new"]]
    print("有效样本:", len(chk), " 次日无数据(停牌):", int(chk["next_date"].isna().sum()))
    print("板分布:\n", chk.groupby("board").size().to_string())

    ok = chk[chk["t1_ret"].notna()].copy()
    print("\n=== 第二日收益（收盘→收盘，含权） ===")
    print(
        ok.groupby("board")["t1_ret"].agg(
            样本="size", 均值="mean", 中位="median",
            胜率=lambda s: (s > 0).mean(),
            最差="min", 最好="max",
        ).round(4).to_string()
    )
    print(
        "全样本: n=%d 均值=%.4f 中位=%.4f 胜率=%.3f 最差=%.4f 最好=%.4f"
        % (len(ok), ok["t1_ret"].mean(), ok["t1_ret"].median(), (ok["t1_ret"] > 0).mean(),
           ok["t1_ret"].min(), ok["t1_ret"].max())
    )
    print("分位:", ok["t1_ret"].quantile([0.05, 0.25, 0.5, 0.75, 0.95]).round(4).to_dict())

    print("\n=== 次日开盘卖出（T+1 open / T close - 1，含权） ===")
    print(
        ok.groupby("board")["t1_open_ret"].agg(
            样本="size", 均值="mean", 中位="median",
            胜率=lambda s: (s > 0).mean(),
        ).round(4).to_string()
    )
    print("全样本: n=%d 均值=%.4f 中位=%.4f 胜率=%.3f"
          % (len(ok), ok["t1_open_ret"].mean(), ok["t1_open_ret"].median(),
             (ok["t1_open_ret"] > 0).mean()))

    print("\n=== 次日可卖性 ===")
    print("次日收盘仍跌停:", int(ok["t1_ld"].sum()), "/", len(ok),
          " 其中一字跌停:", int(ok["t1_one_word_ld"].sum()))
    print("次日开盘即跌停:", int((ok["next_raw_open"] <= ok["next_limit_price"] + 0.001).sum()))

    print("\n=== T 日可买入性 ===")
    print("全天封死买不到:", int(ok["t_sealed"].sum()), "/", len(ok),
          "（其中开盘即封 %d）" % int(ok["t_open_sealed"].sum()))
    print("盘中有打开、可成交:", int(ok["t_buyable"].sum()))

    print("\n=== 首次跌停 vs 连续跌停 ===")
    ok["kind"] = np.where(ok["prev_is_ld"], "连续跌停", "首次跌停")
    print(ok.groupby("kind")["t1_ret"].agg(
        样本="size", 均值="mean", 中位="median", 胜率=lambda s: (s > 0).mean()).round(4).to_string())

    print("\n=== 仅“可买入”样本（盘中有打开） ===")
    buy = ok[ok["t_buyable"]]
    print(buy.groupby("board")["t1_ret"].agg(
        样本="size", 均值="mean", 中位="median", 胜率=lambda s: (s > 0).mean()).round(4).to_string())
    print("合计: n=%d 均值=%.4f 中位=%.4f 胜率=%.3f"
          % (len(buy), buy["t1_ret"].mean(), buy["t1_ret"].median(), (buy["t1_ret"] > 0).mean()))

    # 校验：next_date 是否为紧邻的下一交易日
    all_dates = sorted(px["date"].unique())
    idx = {d: i for i, d in enumerate(all_dates)}
    ok["gap"] = ok["next_date"].map(idx) - ok["date"].map(idx)
    print("\n次日间隔分布(1=紧邻交易日):", ok["gap"].value_counts().to_dict())

    print("\n=== 按跌停日 ===")
    daily = ok.groupby("date").agg(
        家数=("symbol", "size"),
        t1均值=("t1_ret", "mean"), t1中位=("t1_ret", "median"),
        胜率=("t1_ret", lambda s: (s > 0).mean()),
        次日跌停=("t1_ld", "sum"),
    ).round(4)
    print(daily.to_string())

    if ok["next_date"].eq(PARTIAL_DAY).any():
        print("\n注意：%s 的次日收益取自 %s 盘中快照（未收盘），共 %d 条。"
              % (PARTIAL_DAY, PARTIAL_DAY, int(ok["next_date"].eq(PARTIAL_DAY).sum())))

    out = ROOT / ".pytest_tmp"
    out.mkdir(exist_ok=True)
    ld.to_csv(out / "limit_down_t1_detail.csv", index=False, encoding="utf-8-sig")
    print("\n明细已写:", out / "limit_down_t1_detail.csv")


if __name__ == "__main__":
    sys.exit(main())
