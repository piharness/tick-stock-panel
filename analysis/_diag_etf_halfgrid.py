"""半仓 + 网格补仓 vs 一次性满仓：20 日持有期的收益 / 回撤交换比。

## 为什么不用 5min 数据做这件事
5min 只覆盖 2026-09 之后（3 个月、29 个交易日），而「20 日策略」的样本是 2008-2026 的
474 个下跌区间。用 3 个月的数据去验证 18 年的策略，等于用一天的天气验证气候。
这里用日线（2008-2026）做仓位结构，日内 T 的增量单独用上一轮 5min 的结果（+9bp/次）
按次数折算，两者不混算。

## 三个方案
A 满仓：t+1 开盘 100%，t+21 开盘卖
B 半仓不动：t+1 开盘 50%，另 50% 现金（0 收益），t+21 卖
C 半仓 + 网格：t+1 开盘 50%，剩余 50% 在「盘中最低价 ≤ 首买价 × (1−5%)」时补，
  补不到就在 t+21 开盘补（不踏空）

## 输出
analysis/_diag_etf_halfgrid_result.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = Path(__file__).resolve().parent / "_diag_etf_halfgrid_result.json"

MIN_AMT20 = 1.5e7
DD_TRIGGER = -0.35
HOLD = 20
GRID = 0.05          # 补仓触发：较首买价再跌 5%


def main() -> None:
    ap = argparse.ArgumentParser(description="半仓+网格 vs 满仓：20 日持有交换比")
    ap.add_argument("--data", default=str(DATA / "backfill_20261117" / "etf_daily_full.parquet"),
                    help="ETF 日线全量快照路径")
    ap.add_argument("--out", default=str(OUT), help="结果 JSON 输出路径")
    ap.add_argument("--exclude-jumps", action="store_true",
                    help="剔除历史上存在单日 >20%% 跳变（份额拆分/分红）的标的；"
                         "此类标的的 dd52 是假的，会被误判为深度回撤买点")
    args = ap.parse_args()
    d = (pl.read_parquet(args.data)
         .filter(pl.col("close") > 0, pl.col("amount") > 0)
         .sort(["symbol", "date"]))
    d = d.with_columns([
        (pl.col("close") / pl.col("close").shift(1).over("symbol") - 1).alias("ret1"),
        pl.col("amount").rolling_mean(20).over("symbol").alias("amt20"),
    ])
    d = d.with_columns(
        (pl.col("ret1").abs() <= 0.20).alias("clean"),
        (pl.col("close") / pl.col("close").rolling_max(252).over("symbol") - 1).alias("dd52"),
    )
    if args.exclude_jumps:
        # 份额拆分会让 close 单日腰斩，rolling_max 仍记着拆分前的高价，
        # 于是 dd52 变成 −80% 的假深度回撤，被当成买点。整只剔除，不做日级修补。
        jump = d.filter(pl.col("ret1").abs() > 0.20).select("symbol").unique()
        d = d.join(jump, on="symbol", how="anti")
    eps = (d.filter(pl.col("dd52") <= DD_TRIGGER, pl.col("amt20") >= MIN_AMT20, pl.col("clean"))
           .with_columns(pl.col("dd52").shift(1).over("symbol").alias("prev_dd"))
           .filter(pl.col("prev_dd").is_null() | (pl.col("prev_dd") > DD_TRIGGER))
           .select(["symbol", "date"]))

    idx: dict[str, dict[str, np.ndarray]] = {}
    for sym, g in d.group_by("symbol"):
        k = sym[0] if isinstance(sym, tuple) else sym
        idx[k] = dict(date=g["date"].to_numpy(), open=g["open"].to_numpy(),
                      high=g["high"].to_numpy(), low=g["low"].to_numpy(),
                      close=g["close"].to_numpy())

    rows = []
    for r in eps.iter_rows(named=True):
        a = idx[r["symbol"]]
        i0 = int(np.searchsorted(a["date"], np.datetime64(r["date"])))
        if i0 + HOLD + 1 >= len(a["date"]):
            continue
        i1 = i0 + 1                      # t+1 开盘买
        i2 = i0 + 1 + HOLD               # t+21 开盘卖
        p0 = float(a["open"][i1])
        if p0 <= 0:
            continue
        exit_p = float(a["open"][i2])
        lows = a["low"][i1:i2]
        path = a["close"][i1:i2]

        # A 满仓
        rA = exit_p / p0 - 1
        maeA = float(lows.min() / p0 - 1)

        # B 半仓不动（另 50% 现金，收益 0）
        rB = 0.5 * rA
        maeB = 0.5 * maeA

        # C 半仓 + 网格
        trig = p0 * (1 - GRID)
        hit = np.where(lows <= trig)[0]
        if hit.size:
            p_fill = min(float(trig), float(a["open"][i1 + int(hit[0])])) if hit[0] == 0 else float(trig)
            filled = True
        else:
            p_fill = exit_p           # 补不到就在卖出价补，等于回到满仓（但少赚了中间涨幅）
            filled = False
        rC = 0.5 * (exit_p / p0 - 1) + 0.5 * (exit_p / p_fill - 1)
        # 最大浮亏：前 50% 按 p0，后 50% 按实际补仓价
        maeC = 0.5 * (float(lows.min()) / p0 - 1) + 0.5 * (float(lows.min()) / p_fill - 1)

        rows.append(dict(symbol=r["symbol"], date=r["date"],
                         rA=rA, rB=rB, rC=rC, maeA=maeA, maeB=maeB, maeC=maeC,
                         filled=filled,
                         fly=bool(not filled and exit_p > p0),   # 卖飞：没补到且价格涨了
                         rA_win=rA > 0))

    x = pl.DataFrame(rows)
    print("n", x.height, "grid hit", round(float(x["filled"].mean()) * 100, 1), "%")

    def stat(col: str, mae: str) -> dict:
        v = x[col].to_numpy() * 100
        m = x[mae].to_numpy() * 100
        return dict(mean_pct=round(float(v.mean()), 2), med_pct=round(float(np.median(v)), 2),
                    win=round(float((v > 0).mean()) * 100, 1),
                    p10=round(float(np.percentile(v, 10)), 2),
                    p90=round(float(np.percentile(v, 90)), 2),
                    mae_med=round(float(np.median(m)), 2),
                    mae_p10=round(float(np.percentile(m, 10)), 2),
                    # 收益/回撤交换比：每少亏 1 个点，少赚几个点
                    mdd_ratio=round(float(np.median(m) / np.median(v)), 2) if np.median(v) != 0 else None)

    res = dict(
        meta=dict(n=x.height, hold=HOLD, grid=GRID, trigger=DD_TRIGGER,
                  grid_hit=round(float(x["filled"].mean()) * 100, 1),
                  fly_pct=round(float(x["fly"].mean()) * 100, 1)),
        A_full=stat("rA", "maeA"),
        B_half_cash=stat("rB", "maeB"),
        C_half_grid=stat("rC", "maeC"),
    )

    # 分「20 日上涨 / 下跌」看交换比
    for tag, cond in [("20日上涨", pl.col("rA") > 0), ("20日下跌", pl.col("rA") <= 0)]:
        sub = x.filter(cond)
        res[f"split_{tag}"] = dict(
            n=sub.height,
            A_mean=round(float(sub["rA"].mean()) * 100, 2),
            C_mean=round(float(sub["rC"].mean()) * 100, 2),
            A_mae=round(float(sub["maeA"].median()) * 100, 2),
            C_mae=round(float(sub["maeC"].median()) * 100, 2),
        )

    Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2, default=float), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
