"""尾盘隔夜法（战法原口径）：14:45 买入，次日 9:35/10:00/收盘卖出，逐段拆解。

与已有 `_diag_tail_overnight.py` 的分工：
  - 已有版测的是 close[t] → open[t+1]（纯隔夜段，19 年，n=12,117，中位 −95.2bp / 胜率 19.5%）。
  - 本版测的是战法**说的那个买点**：14:45（14:30–14:50 窗口），并把持有段拆成三段：

        14:45 ──A──> 当日收盘 ──B──> 次日开盘 ──C──> 次日 10:00 ──D──> 次日收盘
        买入            (尾盘15分钟)      (纯隔夜)        (早盘)         (对照)

    因为「战法赚的是隔夜溢价」这句话可能是错的：如果 A 正、B 负、C 正，
    那战法真正吃到的是「尾盘动量残渣 + 早盘冲高」，而它为了这两个去承担了 B 的隔夜折价。

筛选六条件（全部在 14:45 可知，无前视）：
  涨幅 3–5% · 量比 >1 · 换手 5–10% · 流通市值 50–200 亿 · 近 20 日有涨停 · 14:45 价 ≥ 当日 VWAP

数据：kline_5min（2024-09-02 → 2026-12-04，546 日，5,578 只）+ 日K 不复权。
单位：5min volume = 日K volume = 手；price = 元/股；vwap = amount/(vol*100)。
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import time
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "analysis/_diag_tail_1445_result.json"

T_0935, T_1000, T_1445, T_1500 = (dt.time(9, 35), dt.time(10, 0),
                                 dt.time(14, 45), dt.time(15, 0))


def day_snapshot(f: Path) -> pl.DataFrame:
    d = pl.read_parquet(f).with_columns(pl.col("datetime").dt.time().alias("t"))
    px = d.filter(pl.col("t") == T_1445).select(["symbol", "close"]).rename({"close": "px"})
    cum = d.filter(pl.col("t") <= T_1445).group_by("symbol").agg(
        pl.col("volume").sum().alias("vol_cum"),
        pl.col("amount").sum().alias("amt_cum"))
    op = d.filter(pl.col("t") == T_0935).select(["symbol", "open"]).rename({"open": "op_0935"})
    c10 = d.filter(pl.col("t") == T_1000).select(["symbol", "close"]).rename({"close": "c_1000"})
    c15 = d.filter(pl.col("t") == T_1500).select(["symbol", "close"]).rename({"close": "c_1500"})
    out = (px.join(cum, on="symbol", how="inner")
             .join(op, on="symbol", how="left")
             .join(c10, on="symbol", how="left")
             .join(c15, on="symbol", how="left"))
    return out.with_columns(pl.lit(f.parent.name.split("date=")[1]).alias("date"))


def load_snapshots() -> pl.DataFrame:
    files = [f for f in sorted((ROOT / "data/kline_5min").glob("date=*/part.parquet"))
             if f.parent.name.split("date=")[1] >= "2024-09-01"]
    parts = []
    for i, f in enumerate(files):
        parts.append(day_snapshot(f))
        if (i + 1) % 150 == 0:
            print(f"  5min {i+1}/{len(files)}", flush=True)
    return pl.concat(parts).with_columns(
        pl.col("date").str.to_date("%Y-%m-%d")).sort(["symbol", "date"])


def load_daily() -> pl.DataFrame:
    files = [f for f in sorted((ROOT / "data/kline_daily_enriched").glob("date=*/part.parquet"))
             if f.parent.name.split("date=")[1] >= "2024-06-01"]
    kl = pl.concat([pl.read_parquet(f).select(
        ["symbol", "date", "raw_close", "volume", "turnover_rate"]) for f in files]
    ).sort(["symbol", "date"]).with_columns([
        pl.col("raw_close").shift(1).over("symbol").alias("prev_raw"),
        (pl.col("raw_close") / pl.col("raw_close").shift(1).over("symbol") - 1).alias("ret1"),
    ])
    kl = kl.with_columns((pl.col("ret1") >= 0.095).fill_null(False).cast(pl.Int32).alias("lu"))
    kl = kl.with_columns(pl.col("lu").shift(1).over("symbol").alias("lu_l1"),
                         pl.col("volume").shift(1).over("symbol").alias("vol_l1"))
    kl = kl.with_columns([
        pl.col("lu_l1").rolling_sum(20, min_samples=1).over("symbol")
        .fill_null(0).alias("lu20_prev"),
        pl.col("vol_l1").rolling_mean(5, min_samples=3).over("symbol").alias("vol_ma5_prev"),
    ])
    return kl


def stats(v: pl.Series, tag: str) -> dict:
    a = np.asarray([x for x in v.drop_nulls().to_list() if x == x], dtype=float)
    if len(a) == 0:
        return {"tag": tag, "n": 0}
    return {"tag": tag, "n": int(len(a)),
            "mean_bp": round(float(a.mean()) * 1e4, 1),
            "median_bp": round(float(np.median(a)) * 1e4, 1),
            "win_pct": round(float((a > 0).mean()) * 100, 1),
            "p10_bp": round(float(np.quantile(a, 0.10)) * 1e4, 0),
            "p90_bp": round(float(np.quantile(a, 0.90)) * 1e4, 0)}


def daily_t(vals: pl.DataFrame, col: str, date_col: str = "date") -> dict:
    """按交易日聚簇：每日一个均值，再看序列的 t（同日多只不独立）。"""
    g = vals.with_columns(pl.col(date_col).alias("d")).group_by("d").agg(
        pl.col(col).mean().alias("m"), pl.len().alias("n")).filter(pl.col("n") >= 3)
    v = g["m"].drop_nulls().drop_nans().to_numpy()
    if len(v) < 3 or v.std(ddof=1) == 0:
        return {"n_days": int(len(v)), "t": None}
    return {"n_days": int(len(v)), "mean_bp": round(float(v.mean()) * 1e4, 1),
            "t": round(float(v.mean() / (v.std(ddof=1) / len(v) ** 0.5)), 2),
            "n_pos": int((v > 0).sum())}


def main() -> int:
    t0 = time.time()
    print("loading snapshots ...", flush=True)
    snap = load_snapshots()
    print(f"  rows={snap.height} ({time.time()-t0:.0f}s)", flush=True)
    kl = load_daily()
    df = snap.join(kl.select(["symbol", "date", "prev_raw", "turnover_rate", "volume",
                              "lu20_prev", "vol_ma5_prev"]),
                   on=["symbol", "date"], how="inner").sort(["symbol", "date"])

    df = df.with_columns([
        (pl.col("amt_cum") / (pl.col("vol_cum") * 100)).alias("vwap"),
        (pl.col("px") / pl.col("prev_raw") - 1).alias("ret_1445"),
        (pl.col("volume") / (pl.col("turnover_rate") / 100)).alias("float_hand"),
    ]).with_columns([
        (pl.col("vol_cum") / pl.col("float_hand") * 100).alias("turn_1445"),
        (pl.col("float_hand") * 100 * pl.col("px") / 1e8).alias("fcap_yi"),
        ((pl.col("vol_cum") / 225) / (pl.col("vol_ma5_prev") / 240)).alias("lb"),
    ])
    # 次日四价（同一 symbol 的下一行；停牌会跳到下一个交易日，按 next_date 记录间隔天数）
    for src, dst in (("op_0935", "n_open"), ("c_1000", "n_1000"), ("c_1500", "n_close")):
        df = df.with_columns(pl.col(src).shift(-1).over("symbol").alias(dst))
    df = df.with_columns(pl.col("date").shift(-1).over("symbol").alias("next_date"))
    df = df.with_columns((pl.col("next_date") - pl.col("date")).dt.total_days().alias("gap_days"))

    # 四段收益（分母一律是 14:45 买入价，便于直接相加）
    df = df.with_columns([
        (pl.col("c_1500") / pl.col("px") - 1).alias("segA"),      # 14:45→当日收盘
        (pl.col("n_open") / pl.col("c_1500") - 1).alias("segB"),   # 当日收盘→次日开盘
        (pl.col("n_1000") / pl.col("n_open") - 1).alias("segC"),   # 次日开盘→次日10:00
        (pl.col("n_open") / pl.col("px") - 1).alias("r_open"),     # 14:45→次日开盘
        (pl.col("n_1000") / pl.col("px") - 1).alias("r_1000"),     # 14:45→次日10:00
        (pl.col("n_close") / pl.col("px") - 1).alias("r_close"),   # 14:45→次日收盘
        (pl.col("n_close") / pl.col("n_open") - 1).alias("r_intra_next"),  # 次日日内
    ])

    res: dict = {"meta": {"window": [str(df["date"].min()), str(df["date"].max())],
                          "days": int(df["date"].n_unique()),
                          "symbols": int(df["symbol"].n_unique()), "rows": df.height}}

    # 隔一天以上的跳空剔除（停牌）
    ok = df.filter((pl.col("gap_days") <= 5) | pl.col("gap_days").is_null())
    base = ok.filter(pl.col("r_1000").is_not_null())
    res["baseline_1445"] = {
        "n": base.height,
        "segA_open15m": stats(base["segA"], "全市场·14:45→收盘"),
        "segB_overnight": stats(base["segB"], "全市场·收盘→次日开盘"),
        "segC_morning": stats(base["segC"], "全市场·次日开盘→10:00"),
        "r_to_open": stats(base["r_open"], "全市场·14:45→次日开盘"),
        "r_to_1000": stats(base["r_1000"], "全市场·14:45→次日10:00"),
    }

    c_ret = (pl.col("ret_1445") >= 0.03) & (pl.col("ret_1445") <= 0.05)
    c_lb = pl.col("lb") > 1
    c_turn = (pl.col("turn_1445") >= 5) & (pl.col("turn_1445") <= 10)
    c_cap = (pl.col("fcap_yi") >= 50) & (pl.col("fcap_yi") <= 200)
    c_lu = pl.col("lu20_prev") >= 1
    c_vwap = pl.col("px") >= pl.col("vwap")
    cond = c_ret & c_lb & c_turn & c_cap & c_lu & c_vwap & pl.col("r_1000").is_not_null()
    sig = ok.filter(cond)
    res["main"] = {
        "n": sig.height, "n_days": int(sig["date"].n_unique()),
        "per_day": round(sig.height / max(1, sig["date"].n_unique()), 2),
        "segA_open15m": stats(sig["segA"], "六条件·14:45→收盘"),
        "segB_overnight": stats(sig["segB"], "六条件·收盘→次日开盘"),
        "segC_morning": stats(sig["segC"], "六条件·次日开盘→10:00"),
        "r_to_open": stats(sig["r_open"], "六条件·14:45→次日开盘"),
        "r_to_1000": stats(sig["r_1000"], "六条件·14:45→次日10:00"),
        "r_to_close": stats(sig["r_close"], "六条件·14:45→次日收盘"),
        "r_intra_next": stats(sig["r_intra_next"], "六条件·次日日内(开盘买收盘卖)"),
    }
    res["main_t"] = {k: daily_t(sig, v) for k, v in
                     (("r_to_1000", "r_1000"), ("r_to_open", "r_open"),
                      ("segA_open15m", "segA"), ("segB_overnight", "segB"),
                      ("segC_morning", "segC"), ("r_intra_next", "r_intra_next"))}

    # 逐条件剥离
    nz = pl.col("r_1000").is_not_null()
    parts = {
        "全部六条": cond,
        "缺·站上均价线": c_ret & c_lb & c_turn & c_cap & c_lu & ~c_vwap & nz,
        "缺·近20日涨停": c_ret & c_lb & c_turn & c_cap & ~c_lu & c_vwap & nz,
        "缺·换手5-10%": c_ret & c_lb & ~c_turn & c_cap & c_lu & c_vwap & nz,
        "缺·量比>1": c_ret & ~c_lb & c_turn & c_cap & c_lu & c_vwap & nz,
        "缺·市值50-200亿": c_ret & c_lb & c_turn & ~c_cap & c_lu & c_vwap & nz,
        "缺·涨幅3-5%": ~c_ret & c_lb & c_turn & c_cap & c_lu & c_vwap & nz,
    }
    res["ablation"] = {}
    for name, c in parts.items():
        sub = ok.filter(c & pl.col("r_1000").is_not_null())
        res["ablation"][name] = {"n": sub.height,
                                 "to_1000": stats(sub["r_1000"], name),
                                 "overnight": stats(sub["segB"], name)}

    # 战法残骸：逐条去掉毒条件后的组合（探索性，非预注册，用于回答「留哪几条」）
    res["variants"] = {}
    variants = {
        "V0 六条全留": cond,
        "V1 去·涨停基因": c_ret & c_lb & c_turn & c_cap & c_vwap & nz,
        "V2 去·涨停基因+量比": c_ret & c_turn & c_cap & c_vwap & nz,
        "V3 只留 涨幅+站上均价": c_ret & c_vwap & nz,
        "V4 只留 站上均价+换手+市值": c_turn & c_cap & c_vwap & nz,
    }
    for name, c in variants.items():
        sub = ok.filter(c)
        res["variants"][name] = {
            "n": sub.height, "per_day": round(sub.height / max(1, sub["date"].n_unique()), 2),
            "to_1000": stats(sub["r_1000"], name),
            "overnight": stats(sub["segB"], name),
            "open15m": stats(sub["segA"], name),
        }

    # 分年 / 分涨幅 / 分情绪
    res["by_year"] = {}
    for y, g in sig.with_columns(pl.col("date").dt.year().alias("y")).group_by("y"):
        res["by_year"][int(y[0])] = {"n": g.height, "to_1000": stats(g["r_1000"], str(y[0]))}

    res["by_ret"] = {}
    for lo, hi, nm in ((0.03, 0.04, "3-4%"), (0.04, 0.05, "4-5%")):
        s2 = sig.filter((pl.col("ret_1445") >= lo) & (pl.col("ret_1445") < hi))
        res["by_ret"][nm] = {"n": s2.height, "to_1000": stats(s2["r_1000"], nm)}

    daily_lu = kl.group_by("date").agg(pl.col("lu").sum().alias("lu_cnt"))
    sig3 = sig.join(daily_lu, on="date", how="left")
    res["by_regime"] = {}
    for lo, hi, nm in ((0, 40, "涨停<40"), (40, 80, "40-80"), (80, 9999, ">80")):
        s3 = sig3.filter((pl.col("lu_cnt") >= lo) & (pl.col("lu_cnt") < hi))
        res["by_regime"][nm] = {"n": s3.height, "to_1000": stats(s3["r_1000"], nm)}

    # 成本
    res["cost"] = {f"{c}bp": stats(sig["r_1000"].drop_nulls() - c / 1e4, f"扣{c}bp")
                   for c in (10, 15, 20)}

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    print(f"\n{time.time()-t0:.0f}s -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
