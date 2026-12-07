"""竞价与首 5 分钟的信息，到底去了哪里？

上一轮用「秩变换 + 线性 OLS」得出"提不动"，这个测法有两个硬伤：
1. 秩变换把尾部压平，而信息通常在尾部（|gap|>3%、|fb|>2%）；
2. 线性假设看不出阈值/交互。

本脚本用三件不依赖线性假设的事复核：
A. **衰减曲线**：fb↑ 减 fb↓ 的价差，按 10:05 / 10:35 / 13:05 / 14:35 / 收盘 五个持有期。
   若价差随时长单调衰减 ⇒ 信息存在但半衰期短，不是"没信息"。
B. **非参数 2D/3D 分箱**：gap × fb（× 放量比）的格子均值，训练集拟合、测试集评估，
   与秩线性模型直接对比 R²。
C. **信息的去向**：同一批特征对 |rest|（振幅）与"收盘涨停"的解释力，对比对方向的解释力。

    backend/.venv/Scripts/python.exe analysis/_diag_first5_nonparam.py
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "_probe_t0"
BP = 1e4


def load() -> pl.DataFrame:
    px = pl.read_parquet(OUT / "intraday_px.parquet")
    fb = pl.read_parquet(OUT / "first_bar.parquet")
    pan = pl.read_parquet(OUT / "panel.parquet",
                          columns=["symbol", "date", "i1", "nbar", "level"])
    gap = pl.read_parquet(OUT / "panel_daily_gap.parquet").select(
        ["symbol", "date", "gap_d", "amount"])
    extra = pl.read_parquet(OUT / "fb_extra.parquet")

    df = (px.join(fb, on=["symbol", "date"], how="inner")
            .join(pan, on=["symbol", "date"], how="inner")
            .join(gap, on=["symbol", "date"], how="left")
            .join(extra, on=["symbol", "date"], how="left")
            .filter(pl.col("nbar") >= 47, pl.col("i1").abs() <= 0.31,
                    pl.col("fb").abs() <= 0.31)
            .sort(["symbol", "date"]))
    df = df.with_columns([
        pl.col("amount").shift(1).over("symbol").alias("prev_amt"),
    ]).with_columns([
        (pl.col("fb_amt") / pl.col("prev_amt").clip(lower_bound=1e6)).alias("fb_sh"),
        ((1 + pl.col("i1")) / (1 + pl.col("fb")) - 1).alias("rest"),
        (pl.col("ccl") / pl.col("c0") - 1).alias("r_cl"),
        (pl.col("c10") / pl.col("c0") - 1).alias("r_10"),
        (pl.col("c1h") / pl.col("c0") - 1).alias("r_1h"),
        (pl.col("c13") / pl.col("c0") - 1).alias("r_13"),
        (pl.col("c14") / pl.col("c0") - 1).alias("r_14"),
    ])
    return df


def daily_t(d: pl.DataFrame, col: str) -> tuple[float, float, int]:
    g = d.group_by("date").agg(pl.col(col).mean()).sort("date").drop_nulls()
    v = g[col].to_numpy()
    if len(v) < 20:
        return float("nan"), float("nan"), len(v)
    return float(v.mean()), float(v.mean() / (v.std(ddof=1) / np.sqrt(len(v)))), len(v)


def decay(df: pl.DataFrame) -> list[dict]:
    """fb↑ 组减 fb↓ 组，逐持有期。"""
    rows = []
    for col, name in [("r_10", "09:35→10:05"), ("r_1h", "09:35→10:35"),
                      ("r_13", "09:35→13:05"), ("r_14", "09:35→14:35"),
                      ("r_cl", "09:35→收盘")]:
        d = df.with_columns(
            pl.when(pl.col("fb") > 0).then(pl.col(col))
            .when(pl.col("fb") < 0).then(-pl.col(col)).otherwise(None).alias("sgn")
        ).filter(pl.col("sgn").is_not_null())
        m, t, n = daily_t(d, "sgn")
        rows.append({"horizon": name, "spread_bp": round(m * BP, 1),
                     "t": round(t, 2), "days": n})
    return rows


BANDS = np.array([-.05, -.03, -.02, -.01, -.005, 0, .005, .01, .02, .03, .05])


def nonparam(df: pl.DataFrame, feats: list[str], nbins: list[int],
             tag: str, fixed: bool = False) -> dict:
    """格子均值（向全局均值收缩），训练 <2026-01-01，测试 ≥2026-01-01。

    `fixed=True` 用经济阈值而不是等分位：gap/fb 在 0 附近有巨大堆积，
    等分位会把 10 档退化成 2 档（尾部直接被丢掉），这正是上一轮"看不见信号"的原因。
    """
    tr = df.filter(pl.col("date") < "2026-01-01")
    te = df.filter(pl.col("date") >= "2026-01-01")
    edges = []
    for f, b in zip(feats, nbins):
        if fixed:
            edges.append(BANDS)
        else:
            q = np.quantile(tr[f].to_numpy(), np.linspace(0, 1, b + 1)[1:-1])
            edges.append(np.unique(q))

    def codes(d: pl.DataFrame) -> np.ndarray:
        idx = []
        for f, e in zip(feats, edges):
            idx.append(np.digitize(d[f].to_numpy(), e))
        return np.ravel_multi_index(idx, tuple(len(e) + 1 for e in edges))

    ctr, cte = codes(tr), codes(te)
    ytr = tr["rest"].to_numpy()
    yte = te["rest"].to_numpy()
    gmean = ytr.mean()
    ncell = int(max(ctr.max(), cte.max()) + 1)
    s = np.bincount(ctr, weights=ytr, minlength=ncell)
    c = np.bincount(ctr, minlength=ncell)
    K = 300.0
    table = (s + K * gmean) / (c + K)
    pred = table[cte]
    r2 = 1 - ((yte - pred) ** 2).sum() / ((yte - yte.mean()) ** 2).sum()
    rx = yte - te["rest"].mean()
    hit = float(np.mean(np.sign(pred) == np.sign(rx)))
    # 五分位
    q = np.ceil((np.argsort(np.argsort(pred)) + 1) / len(pred) * 5)
    qm = [float(yte[q == i].mean()) * BP for i in range(1, 6)]
    return {"tag": tag, "cells": ncell, "r2": round(float(r2), 5),
            "hit_rel": round(100 * hit, 2),
            "q": [round(x, 1) for x in qm],
            "spread_bp": round(qm[-1] - qm[0], 1),
            "n_test": int(len(yte))}


def main() -> None:
    df = load()
    res: dict = {"sample": {"n": df.height, "days": df["date"].n_unique()}}
    print(f"[sample] {df.height:,} / {df['date'].n_unique()} 天")

    # ---- A. 衰减 ----
    print("\n[A] 首 5 分钟方向的延续价差，随持有期")
    dec = decay(df)
    for r in dec:
        print(f"  {r['horizon']:14s} {r['spread_bp']:+7.1f}bp  t={r['t']:6.2f}")
    res["decay"] = dec

    # ---- B. 非参数 vs 线性 ----
    print("\n[B] 非参数分箱（训练<2026-01-01，测试≥2026-01-01）")
    cases = [
        (["fb"], [10], "fb 10 等分位", False),
        (["fb"], [10], "fb 固定 12 档", True),
        (["gap_d"], [10], "gap 10 等分位", False),
        (["gap_d"], [10], "gap 固定 12 档", True),
        (["fb", "gap_d"], [10, 10], "fb×gap 等分位", False),
        (["fb", "gap_d"], [10, 10], "fb×gap 固定档", True),
    ]
    rows = []
    for feats, nb, tag, fx in cases:
        r = nonparam(df, feats, nb, tag, fx)
        rows.append(r)
        print(f"  {tag:16s} 格数 {r['cells']:>4}  R²={r['r2']:+.5f}  "
              f"相对命中 {r['hit_rel']:.2f}%  Q5−Q1 {r['spread_bp']:+7.1f}bp")
    res["nonparam"] = rows

    # ---- C. 信息去了哪里 ----
    print("\n[C] 同一批特征对不同目标")
    df = df.with_columns([
        pl.col("rest").abs().alias("abs_rest"),
        (pl.col("i1") >= 0.095).cast(pl.Float64).alias("lim_up"),
    ])
    targets = [("rest", "09:35 后方向"), ("abs_rest", "09:35 后振幅"),
               ("lim_up", "收盘涨停"), ("r_cl", "09:35→收盘收益")]
    feats = [("fb", "首5分钟"), ("gap_d", "竞价缺口"), ("fb_sh", "首根放量"),
             ("mkt_fb", "大盘首5分钟")]
    df = df.with_columns(pl.col("fb").mean().over("date").alias("mkt_fb"))
    tab = []
    for fc, fn in feats:
        line = {"feat": fn}
        for tc, tn in targets:
            d = df.select([fc, tc]).drop_nulls()
            ic = float(pl.DataFrame({"a": d[fc], "b": d[tc]}).select(
                pl.corr("a", "b", method="spearman")).item())
            line[tn] = round(ic, 4)
        tab.append(line)
        print(f"  {fn:10s} " + "  ".join(f"{tn}={line[tn]:+.4f}" for _, tn in targets))
    res["ic_table"] = tab

    # ---- D. 组合口径：竞价缺口的日度组合收益（每天等权买入该档） ----
    print("\n[D] 组合口径（每日等权，09:35 建仓 → 收盘平）")
    def port(sub: pl.DataFrame, tag: str) -> dict:
        d = (sub.group_by("date")
                .agg([pl.col("rest").mean().alias("r"), pl.len().alias("n")])
                .sort("date").drop_nulls())
        v = d["r"].to_numpy()
        m, t = float(v.mean()), float(v.mean() / (v.std(ddof=1) / np.sqrt(len(v))))
        out = {"tag": tag, "days": len(v), "mean_bp": round(m * BP, 1),
               "t": round(t, 2), "median_bp": round(float(np.median(v)) * BP, 1),
               "pos_days": round(100 * float((v > 0).mean()), 1),
               "worst_bp": round(float(v.min()) * BP, 1),
               "avg_names": round(float(d["n"].mean()), 0)}
        print(f"  {tag:16s} {out['mean_bp']:+7.1f}bp t={out['t']:6.2f} "
              f"中位 {out['median_bp']:+6.1f} 正日 {out['pos_days']:4.1f}% "
              f"最差 {out['worst_bp']:+.0f}bp 均 {out['avg_names']:.0f} 只")
        return out

    rows = []
    rows.append(port(df.filter(pl.col("gap_d") <= -0.03), "gap≤-3% 买入"))
    rows.append(port(df.filter(pl.col("gap_d") <= -0.05), "gap≤-5% 买入"))
    rows.append(port(df.filter(pl.col("gap_d") >= 0.03), "gap≥+3% 卖出"))
    rows.append(port(df.filter(pl.col("gap_d") >= 0.05), "gap≥+5% 卖出"))
    sell_ok = df.filter(pl.col("gap_d") >= 0.03, pl.col("gap_d") < 0.094)
    rows.append(port(sell_ok, "gap3~9.4% 卖出"))
    for y in ["2025", "2026"]:
        rows.append(port(sell_ok.filter(pl.col("date").str.slice(0, 4) == y), f"  卖出 {y}"))
    res["portfolio"] = rows

    out = ROOT / "analysis" / "_diag_first5_nonparam.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[wrote] {out}")


if __name__ == "__main__":
    main()
