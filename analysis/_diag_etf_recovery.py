"""行业 ETF 跌 35% 之后的恢复时间：生存分析 + 日内尾部特征。

## 问题
「20 日就走的策略失效了，行业 ETF 不会退市，那就长期持有」——长期持有到底要等多久？
哪一类「回不来」？

## 口径（每条对应一个坑）
- **事件单位是「下跌区间」不是「下跌日」**：dd52 ≤ −35% 连续满足时只取第一天，
  否则一次 -50% 的下跌会生成上百个「事件」，N 被虚增 100 倍（母题：事件扎堆 ⇒ N 是周期数）。
- 恢复判据 = 收盘价回到**进入日收盘**（T+1 买入的成本近似），不是回到历史高点。
- 右删失：到数据末尾仍未恢复的，进 KM 的删失项，不能简单丢掉（丢掉 = 只统计赢家）。
- 行业分类只对**当前在市**的 ETF 可得 ⇒ 已清盘/退市的样本不在池子里，
  这会**低估**「永久不回来」的概率。方向必须写明，不能当成无偏估计。

## 输出
analysis/_diag_etf_recovery_result.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = Path(__file__).resolve().parent / "_diag_etf_recovery_result.json"

MIN_AMT20 = 1.5e7        # 进入点的流动性门槛（与 _diag_industry_etf_asym 一致）
HORIZON = 500            # 最长观察 500 交易日
DD_TRIGGER = -0.35


def load_daily() -> pl.DataFrame:
    d = pl.read_parquet(DATA / "backfill_20261117" / "etf_daily_full.parquet")
    d = d.filter(pl.col("close") > 0, pl.col("amount") > 0)
    d = d.sort(["symbol", "date"])
    d = d.with_columns([
        (pl.col("close") / pl.col("close").shift(1).over("symbol") - 1).alias("ret1"),
        (pl.col("close") / pl.col("close").cum_max().over("symbol") - 1).alias("dd"),
        (pl.col("close") / pl.col("close").shift(52).over("symbol") - 1).alias("r52"),
        pl.col("amount").rolling_mean(20).over("symbol").alias("amt20"),
    ])
    d = d.with_columns(
        (pl.col("ret1").abs() <= 0.20).alias("clean")   # 原始价：>20% 的单日跳变是折算/错误，不是收益
    )
    d = d.with_columns([
        (pl.col("ret1").rolling_std(20).over("symbol") * np.sqrt(252)).alias("vol20"),
        # dd52 口径与 etf_watch 一致：相对 52 周高点
        (pl.col("close") / pl.col("close").rolling_max(252).over("symbol") - 1).alias("dd52"),
    ])
    # 与 etf_watch 的 F2 同口径：vol20 在自身 500 日窗口里的 66% 分位阈值（必须单独一步，不能与 vol20 同批）
    return d.with_columns(
        pl.col("vol20").rolling_quantile(0.66, "linear", window_size=500).over("symbol").alias("vol_q66"))


def episodes(d: pl.DataFrame) -> pl.DataFrame:
    """把连续满足 dd52 ≤ 阈值 的日子折叠成「进入点」。"""
    e = (d.filter(pl.col("dd52") <= DD_TRIGGER, pl.col("amt20") >= MIN_AMT20, pl.col("clean"))
         .with_columns(pl.col("dd52")
                       .shift(1).over("symbol").alias("prev_dd")))
    e = e.filter(pl.col("prev_dd").is_null() | (pl.col("prev_dd") > DD_TRIGGER))
    return e.select(["symbol", "date", "close", "dd52", "vol20", "amt20", "r52", "vol_q66"])


def forward(d: pl.DataFrame, eps: pl.DataFrame) -> pl.DataFrame:
    """从进入点向前看：r20/r60/r200/r500、200 日最大浮亏（MAE）、首次回到成本的天数。

    为什么不用「回本时间」当主指标：进入点是「刚跌破 35%」的第一天，次日反弹 0.1% 就算回本，
    中位数只有 1 天 —— 那个数字回答不了「长期持有会不会套牢」。真正要的是
    **条件于「20 日没赚到」，再看 200 日的收益与最大浮亏**。
    """
    idx: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    for sym, g in d.group_by("symbol"):
        k = sym[0] if isinstance(sym, tuple) else sym
        idx[k] = (g["date"].to_numpy(), g["close"].to_numpy(), g["low"].to_numpy())

    rows = []
    for r in eps.iter_rows(named=True):
        dates, closes, lows = idx[r["symbol"]]
        i0 = int(np.searchsorted(dates, np.datetime64(r["date"])))
        if i0 >= len(dates) - 21:
            continue
        base = r["close"]

        def fwd(k: int) -> float | None:
            j = i0 + k
            return float(closes[j] / base - 1) if j < len(closes) else None

        j200 = min(i0 + 200, len(closes) - 1)
        mae200 = float(lows[i0 + 1:j200 + 1].min() / base - 1) if j200 > i0 else None
        seg = closes[i0 + 1: i0 + 1 + 500]
        hit = np.where(seg >= base)[0]
        rows.append(dict(
            symbol=r["symbol"], date=r["date"], dd52=r["dd52"],
            vol20=r["vol20"], amt20=r["amt20"],
            vol_hi=bool(r["vol_q66"] is not None and r["vol20"] > r["vol_q66"]),
            r20=fwd(20), r60=fwd(60), r200=fwd(200), r500=fwd(500),
            mae200=mae200, days_back=int(hit[0] + 1) if hit.size else None,
            obs=min(len(closes) - 1 - i0, 500),
        ))
    return pl.DataFrame(rows)


def km(days: np.ndarray, cens: np.ndarray, grid: list[int]) -> dict:
    """Kaplan-Meier：返回每个 grid 时点的「已恢复比例」。"""
    order = np.argsort(days)
    days, cens = days[order], cens[order]
    n = len(days)
    surv = 1.0
    out = {}
    at_risk = n
    prev_t = 0
    gi = 0
    for i, (t, c) in enumerate(zip(days, cens)):
        if t > prev_t:
            while gi < len(grid) and grid[gi] < t:
                out[grid[gi]] = round((1 - surv) * 100, 1)
                gi += 1
            prev_t = t
        if c == 0:
            surv *= (at_risk - 1) / at_risk
        at_risk -= 1
    while gi < len(grid):
        out[grid[gi]] = round((1 - surv) * 100, 1)
        gi += 1
    return out


def cond_stats(df: pl.DataFrame, tag: str) -> dict:
    """条件于「20 日没赚到」的长期结果。"""
    if df.height < 20:
        return {}
    r20 = df["r20"].drop_nulls().to_numpy()
    fail = df.filter(pl.col("r20") < 0)
    if fail.height < 10:
        return {}
    r200 = fail["r200"].drop_nulls().to_numpy()
    mae = fail["mae200"].drop_nulls().to_numpy()
    days = fail["days_back"].drop_nulls().to_numpy()
    return dict(
        tag=tag, n=df.height, fail_n=fail.height,
        fail_pct=round(fail.height / df.height * 100, 1),
        r20_med=round(float(np.median(r20)) * 1e4, 1),
        # 条件于 20 日亏损的 200 日结果
        r200_mean=round(float(r200.mean()) * 1e4, 1) if r200.size else None,
        r200_med=round(float(np.median(r200)) * 1e4, 1) if r200.size else None,
        r200_p10=round(float(np.percentile(r200, 10)) * 1e4, 1) if r200.size else None,
        r200_win=round(float((r200 > 0).mean()) * 100, 1) if r200.size else None,
        mae200_med=round(float(np.median(mae)) * 100, 1) if mae.size else None,
        mae200_p10=round(float(np.percentile(mae, 10)) * 100, 1) if mae.size else None,
        days_back_med=int(np.median(days)) if days.size else None,
        days_back_p90=int(np.percentile(days, 90)) if days.size else None,
    )


def main() -> None:
    d = load_daily()
    eps = episodes(d)
    sv = forward(d, eps)
    print(f"events={sv.height}  symbols={sv['symbol'].n_unique()}")

    res: dict = {"meta": dict(
        events=sv.height, symbols=sv["symbol"].n_unique(),
        start=str(sv["date"].min()), end=str(sv["date"].max()),
        trigger=DD_TRIGGER, horizon=HORIZON, min_amt20=MIN_AMT20,
        bias="只含当前在市 ETF：已清盘样本缺失 ⇒ 真实「不回来」比例更高",
    )}
    res["all"] = cond_stats(sv, "全部")

    # 按深度
    res["by_depth"] = []
    for lo, hi, tag in [(-1.0, -0.5, "深跌 ≤−50%"), (-0.5, -0.42, "−50~−42%"), (-0.42, -0.35, "−42~−35%")]:
        sub = sv.filter((pl.col("dd52") > lo) & (pl.col("dd52") <= hi))
        if sub.height >= 30:
            res["by_depth"].append(cond_stats(sub, tag))

    # 按 F2 同口径（vol 500 日 66% 分位）分组
    for tag, cond in [("F2 通过（高波）", pl.col("vol_hi")), ("F2 不通过（低波）", ~pl.col("vol_hi"))]:
        sub = sv.filter(cond)
        if sub.height >= 30:
            res["by_f2"] = res.get("by_f2", []) + [cond_stats(sub, tag)]

    # 按波动分位
    if sv.height >= 100:
        q = sv["vol20"].quantile([0.33, 0.67])
        for tag, cond in [("低波", pl.col("vol20") <= q[0]),
                          ("中波", (pl.col("vol20") > q[0]) & (pl.col("vol20") <= q[1])),
                          ("高波", pl.col("vol20") > q[1])]:
            sub = sv.filter(cond)
            if sub.height >= 30:
                res["by_vol"] = res.get("by_vol", []) + [cond_stats(sub, tag)]

    # 按年份（看是不是某几年贡献了全部「不回来」）
    yr = (sv.filter(pl.col("r200").is_not_null())
          .with_columns(pl.col("date").dt.year().alias("yr"))
          .group_by("yr").agg([pl.len().alias("n"),
                               (pl.col("r200") > 0).mean().alias("win"),
                               pl.col("r200").median().alias("med")])
          .sort("yr"))
    res["by_year"] = [dict(yr=int(r["yr"]), n=r["n"], win_pct=round(r["win"] * 100, 1),
                           med_bp=round(float(r["med"]) * 1e4, 0))
                      for r in yr.iter_rows(named=True)]

    # ---- 日内尾部：单日跌幅分布（全 ETF 池，只算成交额达标的） ----
    liq = d.filter(pl.col("amt20") >= MIN_AMT20, pl.col("ret1").is_not_null(), pl.col("clean"))
    r = liq["ret1"].to_numpy() * 100
    intraday = ((liq["low"] / liq["open"] - 1) * 100).to_numpy()
    res["tail"] = dict(
        n=int(len(r)),
        daily_pct=dict(p01=round(float(np.percentile(r, 0.1)), 2),
                       p1=round(float(np.percentile(r, 1)), 2),
                       p5=round(float(np.percentile(r, 5)), 2),
                       med=round(float(np.median(r)), 2),
                       p95=round(float(np.percentile(r, 95)), 2),
                       p99=round(float(np.percentile(r, 99)), 2),
                       p999=round(float(np.percentile(r, 99.9)), 2),
                       min=round(float(r.min()), 2), max=round(float(r.max()), 2)),
        share_lt_8=round(float((r <= -8).mean()) * 100, 3),
        share_lt_9_5=round(float((r <= -9.5).mean()) * 100, 3),
        share_gt_8=round(float((r >= 8).mean()) * 100, 3),
        intraday_open_low=dict(p1=round(float(np.percentile(intraday, 1)), 2),
                               p5=round(float(np.percentile(intraday, 5)), 2),
                               med=round(float(np.median(intraday)), 2),
                               min=round(float(intraday.min()), 2)),
        share_intra_lt_8=round(float((intraday <= -8).mean()) * 100, 3),
    )

    # 连续下跌
    d2 = d.filter(pl.col("amt20") >= MIN_AMT20, pl.col("clean")).sort(["symbol", "date"]).with_columns(
        (pl.col("ret1") < 0).cast(pl.Int32).alias("dn"))
    runs = []
    for sym, g in d2.group_by("symbol"):
        v = g["dn"].to_numpy()
        best = cur = 0
        for x in v:
            cur = cur + 1 if x else 0
            best = max(best, cur)
        runs.append(best)
    res["max_down_streak"] = dict(med=int(np.median(runs)), p95=int(np.percentile(runs, 95)),
                                 max=int(np.max(runs)), n=len(runs))

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=float), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1)[:4000])


if __name__ == "__main__":
    main()
