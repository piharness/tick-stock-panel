"""早盘首 5 分钟方向，能不能确定全天方向？

## 问题
「09:30→09:35 这根 5 分钟 bar 的方向，和全天收盘方向同向的概率有多高？」
高命中率是否等于「可用来判方向」？

## 三个必须拆开的量
1. `fb`   = 首根 bar 收盘/开盘 − 1（09:30→09:35，09:35 已知）
2. `i1`   = 收盘/开盘 − 1（全天）
3. `rest` = 收盘/首根收盘 − 1（09:35→收盘）

`i1 = (1+fb)(1+rest) − 1`。于是 **`sign(fb)==sign(i1)` 的命中率天然被
`fb` 自己抬高**：哪怕 `rest` 完全是噪声，只要 fb 有 1% 的位移，全天就已经
偏向同向。真正回答「走势被确定了吗」的不是 `i1` 命中率，而是 `rest`：
09:35 之后还愿不愿意沿着同一方向走，以及**扣掉 12bp 后还剩多少 bp**。

## 口径
- 样本：`_probe_t0/first_bar.parquet` × `panel.parquet`，2024-11-06..2026-11-16，
  492 个交易日、263.9 万股票日，两者 join 100%。
- 两个收益都是**当日内部比值**，5min 那 12% 的「逐标的常数缩放」在分子分母同时
  出现、自动约掉，不需要剔除。
- 剔除：`nbar<47`（当日 bar 不全）、`|i1|>31%`、`|fb|>31%`（涨跌停制度外，
  属数据错误或次新首日无涨跌幅）。
- 统计量按**交易日**聚类：先算每日截面等权均值，再对日序列做 t（事件扎堆时
  股票日级 t 会虚高）。
- 成本 12bp 往返，`*_net` 列已扣。

## 跑法
    backend/.venv/Scripts/python.exe analysis/_diag_first5_determines_day.py
输出同目录同名 `.json`。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = DATA / "_probe_t0"
COST = 12.0 / 1e4
BP = 1e4


def load() -> pl.DataFrame:
    fb = pl.read_parquet(OUT / "first_bar.parquet")
    p = pl.read_parquet(OUT / "panel.parquet",
                        columns=["symbol", "date", "i1", "i30", "nbar", "level",
                                 "p_amount", "turn"])
    df = (fb.join(p, on=["symbol", "date"], how="inner")
          .filter(pl.col("nbar") >= 47,
                  pl.col("i1").abs() <= 0.31,
                  pl.col("fb").abs() <= 0.31)
          .with_columns([
              ((1 + pl.col("i1")) / (1 + pl.col("fb"))).alias("_g"),
          ])
          .with_columns((pl.col("_g") - 1).alias("rest"))
          .with_columns([
              pl.col("fb").sign().alias("sb"),
              pl.col("i1").sign().alias("s1"),
              pl.col("i30").sign().alias("s30"),
              pl.col("rest").sign().alias("sr"),
          ]))
    return df


def daily_t(daily: pl.Series) -> tuple[float, float, int]:
    v = daily.drop_nulls().to_numpy().astype(float)
    if len(v) < 30:
        return float("nan"), float("nan"), len(v)
    return float(v.mean()), float(v.mean() / (v.std(ddof=1) / np.sqrt(len(v)))), len(v)


def agg_daily(df: pl.DataFrame, exprs: dict[str, pl.Expr]) -> dict:
    daily = df.group_by("date").agg([e.alias(k) for k, e in exprs.items()]).sort("date")
    out = {"days": daily.height}
    for k in exprs:
        m, t, n = daily_t(daily[k])
        out[k] = {"mean": m, "t": t, "n_days": n}
    return out


def pct(x: float) -> float:
    return round(100 * x, 2)


def main() -> None:
    df = load()
    res: dict = {}

    n_all = df.height
    n_fb0 = df.filter(pl.col("fb") == 0).height
    res["sample"] = {
        "stock_days": n_all,
        "days": df["date"].n_unique(),
        "symbols": df["symbol"].n_unique(),
        "start": df["date"].min(),
        "end": df["date"].max(),
        "fb_zero_share": round(n_fb0 / n_all, 4),
        "base_up": round(df.filter(pl.col("i1") > 0).height / n_all, 4),
        "base_rest_up": round(df.filter(pl.col("rest") > 0).height / n_all, 4),
    }
    print(f"[sample] {n_all:,} 股票日 / {res['sample']['days']} 天 / "
          f"{res['sample']['symbols']} 只 · fb=0 占 {res['sample']['fb_zero_share']:.2%} "
          f"· 全天上涨占比 {res['sample']['base_up']:.2%}")

    # ---- 1. 命中率：三套 sign 一致率 ----
    d = df.filter(pl.col("fb") != 0)
    hit = agg_daily(d, {
        "hit_day": (pl.col("s1") == pl.col("sb")).cast(pl.Float64).mean(),
        "hit_rest": (pl.col("sr") == pl.col("sb")).cast(pl.Float64).mean(),
        "up_if_fbup": (pl.col("i1") > 0).filter(pl.col("sb") > 0).mean(),
        "dn_if_fbdn": (pl.col("i1") < 0).filter(pl.col("sb") < 0).mean(),
        "rest_up_if_fbup": (pl.col("rest") > 0).filter(pl.col("sb") > 0).mean(),
        "rest_dn_if_fbdn": (pl.col("rest") < 0).filter(pl.col("sb") < 0).mean(),
        "reversal_if_fbup": (pl.col("i1") < 0).filter(pl.col("sb") > 0).mean(),
        "reversal_if_fbdn": (pl.col("i1") > 0).filter(pl.col("sb") < 0).mean(),
    })
    res["hit"] = {k: {"pct": pct(v["mean"]), "t": round(v["t"], 2),
                      "n_days": v["n_days"]} for k, v in hit.items()
                  if isinstance(v, dict) and "mean" in v}
    print("\n[命中率] 首 5 分钟方向 vs 全天方向")
    print(f"  全天同向        {res['hit']['hit_day']['pct']:.2f}%  t={res['hit']['hit_day']['t']}")
    print(f"  fb↑ → 全天↑     {res['hit']['up_if_fbup']['pct']:.2f}%")
    print(f"  fb↓ → 全天↓     {res['hit']['dn_if_fbdn']['pct']:.2f}%")
    print(f"  fb↑ → 全天↓(反转) {res['hit']['reversal_if_fbup']['pct']:.2f}%")
    print(f"  只看 09:35 之后：同向 {res['hit']['hit_rest']['pct']:.2f}%  "
          f"t={res['hit']['hit_rest']['t']}")

    # ---- 2. 按 |fb| 分档：幅度越大越"确定"吗 ----
    edges = [0.0, 0.001, 0.002, 0.005, 0.01, 0.02, 0.31]
    labels = ["0~0.1%", "0.1~0.2%", "0.2~0.5%", "0.5~1%", "1~2%", ">2%"]
    dd = d.with_columns(pl.col("fb").abs().alias("afb")).with_columns(
        pl.col("afb").cut(edges[1:-1], labels=labels).alias("bucket"))
    by_mag = []
    for lb in labels:
        g = dd.filter(pl.col("bucket") == lb)
        if g.height < 1000:
            continue
        a = agg_daily(g, {"hit_day": (pl.col("s1") == pl.col("sb")).cast(pl.Float64).mean(),
                          "hit_rest": (pl.col("sr") == pl.col("sb")).cast(pl.Float64).mean()})
        by_mag.append({"|fb|": lb, "n": g.height,
                       "hit_day": pct(a["hit_day"]["mean"]),
                       "hit_rest": pct(a["hit_rest"]["mean"]),
                       "hit_rest_t": round(a["hit_rest"]["t"], 2)})
        print(f"  |fb| {lb:9s} n={g.height:>7,}  全天命中 {by_mag[-1]['hit_day']:.2f}%"
              f"  09:35后命中 {by_mag[-1]['hit_rest']:.2f}% (t={by_mag[-1]['hit_rest_t']})")
    res["by_magnitude"] = by_mag

    # ---- 3. 收益：按 fb 固定档，09:35 买 → 收盘卖 ----
    b_edges = [-0.31, -0.03, -0.02, -0.01, -0.005, 0.0, 0.005, 0.01, 0.02, 0.03, 0.31]
    b_labels = ["≤−3%", "−3~−2%", "−2~−1%", "−1~−0.5%", "−0.5~0", "0~0.5%",
                "0.5~1%", "1~2%", "2~3%", "≥3%"]
    dz = df.with_columns(
        pl.col("fb").cut(b_edges[1:-1], labels=b_labels).alias("bucket"))
    rows = []
    for lb in b_labels:
        g = dz.filter(pl.col("bucket") == lb)
        if g.height < 1000:
            continue
        a = agg_daily(g, {"day": pl.col("i1").mean(), "rest": pl.col("rest").mean()})
        rows.append({"fb 档": lb, "n": g.height,
                     "day_bp": round(a["day"]["mean"] * BP, 1),
                     "day_t": round(a["day"]["t"], 2),
                     "rest_bp": round(a["rest"]["mean"] * BP, 1),
                     "rest_t": round(a["rest"]["t"], 2)})
        print(f"  fb {lb:9s} n={g.height:>7,}  全天 {rows[-1]['day_bp']:>7.1f}bp"
              f"  09:35后 {rows[-1]['rest_bp']:>7.1f}bp (t={rows[-1]['rest_t']})")
    res["by_bucket"] = rows

    # ---- 4. 分年稳定 ----
    dy = df.with_columns(pl.col("date").str.slice(0, 4).alias("yr"))
    by_year = []
    for yr in ["2024", "2025", "2026"]:
        g = dy.filter((pl.col("yr") == yr) & (pl.col("fb") != 0))
        if g.height < 1000:
            continue
        a = agg_daily(g, {"hit_day": (pl.col("s1") == pl.col("sb")).cast(pl.Float64).mean(),
                          "hit_rest": (pl.col("sr") == pl.col("sb")).cast(pl.Float64).mean()})
        rest_up = g.filter(pl.col("sb") > 0)["rest"].mean()
        rest_dn = g.filter(pl.col("sb") < 0)["rest"].mean()
        by_year.append({"year": yr, "n": g.height, "days": g["date"].n_unique(),
                        "hit_day": pct(a["hit_day"]["mean"]),
                        "hit_rest": pct(a["hit_rest"]["mean"]),
                        "hit_rest_t": round(a["hit_rest"]["t"], 2),
                        "rest_after_up_bp": round(float(rest_up) * BP, 1),
                        "rest_after_dn_bp": round(float(rest_dn) * BP, 1)})
        print(f"  {yr} n={g.height:>7,}  全天命中 {by_year[-1]['hit_day']:.2f}%"
              f"  09:35后命中 {by_year[-1]['hit_rest']:.2f}%"
              f"  fb↑后 {by_year[-1]['rest_after_up_bp']:+.1f}bp"
              f"  fb↓后 {by_year[-1]['rest_after_dn_bp']:+.1f}bp")
    res["by_year"] = by_year

    # ---- 5. 30 分钟对比：看得越久是不是越"确定" ----
    d30 = df.filter((pl.col("fb") != 0) & (pl.col("i30") != 0))
    a30 = agg_daily(d30, {"hit_day": (pl.col("s1") == pl.col("s30")).cast(pl.Float64).mean()})
    # 09:35→10:00 与 09:30→09:35 的关系：30min 是否更容易"确定"
    res["i30"] = {"hit_day": pct(a30["hit_day"]["mean"]), "t": round(a30["hit_day"]["t"], 2),
                  "n": d30.height}
    print(f"\n[对比] 首 30 分钟方向 vs 全天：{res['i30']['hit_day']:.2f}%"
          f" (t={res['i30']['t']})，首 5 分钟为 {res['hit']['hit_day']['pct']:.2f}%")

    # ---- 6. 扣掉 gap 之后，fb 还有没有增量 ----
    gap = pl.read_parquet(OUT / "panel_daily_gap.parquet")
    dg = (df.join(gap, on=["symbol", "date"], how="inner")
          .filter(pl.col("gap_d").abs() <= 0.31))
    dg = dg.with_columns([
        pl.col("gap_d").sign().alias("sg"),
        ((1 + pl.col("i1")) / (1 + pl.col("gap_d")) - 1).alias("rest_gap"),
    ])
    rows = []
    for gs, name in [(1, "高开"), (-1, "低开")]:
        for fs, fname in [(1, "fb↑"), (-1, "fb↓")]:
            g = dg.filter(pl.col("sg") == gs, pl.col("sb") == fs)
            if g.height < 1000:
                continue
            a = agg_daily(g, {"day": pl.col("i1").mean(), "rest": pl.col("rest").mean()})
            rows.append({"gap": name, "fb": fname, "n": g.height,
                         "day_bp": round(a["day"]["mean"] * BP, 1),
                         "rest_bp": round(a["rest"]["mean"] * BP, 1),
                         "rest_t": round(a["rest"]["t"], 2)})
            print(f"  {name} + {fname}: n={g.height:>7,}  全天 {rows[-1]['day_bp']:>7.1f}bp"
                  f"  09:35后 {rows[-1]['rest_bp']:>7.1f}bp (t={rows[-1]['rest_t']})")
    res["gap_control"] = rows

    # ---- 7. 分阶层 / 流动性 ----
    rows = []
    for lv in ["core", "active", "background", "silent"]:
        g = df.filter((pl.col("level") == lv) & (pl.col("fb") != 0))
        if g.height < 1000:
            continue
        a = agg_daily(g, {"hit_day": (pl.col("s1") == pl.col("sb")).cast(pl.Float64).mean(),
                          "hit_rest": (pl.col("sr") == pl.col("sb")).cast(pl.Float64).mean()})
        ru = g.filter(pl.col("sb") > 0)["rest"].mean()
        rd = g.filter(pl.col("sb") < 0)["rest"].mean()
        rows.append({"level": lv, "n": g.height,
                     "hit_day": pct(a["hit_day"]["mean"]),
                     "hit_rest": pct(a["hit_rest"]["mean"]),
                     "rest_after_up_bp": round(float(ru) * BP, 1),
                     "rest_after_dn_bp": round(float(rd) * BP, 1)})
        print(f"  阶层 {lv:10s} n={g.height:>7,} 全天命中 {rows[-1]['hit_day']:.2f}%"
              f" 09:35后 {rows[-1]['hit_rest']:.2f}%"
              f" | fb↑ {rows[-1]['rest_after_up_bp']:+.1f}bp"
              f" fb↓ {rows[-1]['rest_after_dn_bp']:+.1f}bp")
    res["by_level"] = rows

    # ---- 8. 相关性：fb 与 rest 是否漂移 ----
    res["corr"] = {
        "pooled_spearman_fb_i1": round(float(
            pl.DataFrame({"a": df["fb"], "b": df["i1"]}).select(
                pl.corr("a", "b", method="spearman")).item()), 4),
        "pooled_spearman_fb_rest": round(float(
            pl.DataFrame({"a": df["fb"], "b": df["rest"]}).select(
                pl.corr("a", "b", method="spearman")).item()), 4),
    }
    print(f"\n[相关] spearman(fb, i1)={res['corr']['pooled_spearman_fb_i1']}  "
          f"spearman(fb, rest)={res['corr']['pooled_spearman_fb_rest']}")

    # ---- 9. 置换对照：打乱当日 rest，命中率还剩多少 ----
    # 若打乱后仍是 65%，说明「首 5 分钟方向」对之后的价格零增量信息，
    # 65% 全部来自 fb 本身是 i1 的一个组成项（机械重叠）。
    import numpy as _np
    rng = _np.random.default_rng(20261207)
    null_hits, real_hits = [], []
    for key, g in df.filter(pl.col("fb") != 0).group_by("date"):
        fb_ = g["fb"].to_numpy()
        i1_ = g["i1"].to_numpy()
        rest_ = g["rest"].to_numpy()
        real_hits.append(_np.mean(_np.sign(i1_) == _np.sign(fb_)))
        perm = rng.permutation(rest_)
        i1_null = (1 + fb_) * (1 + perm) - 1
        null_hits.append(_np.mean(_np.sign(i1_null) == _np.sign(fb_)))
    null_hits = _np.array(null_hits)
    res["permutation_null"] = {
        "real_hit_pct": round(100 * float(_np.mean(real_hits)), 2),
        "null_hit_pct": round(100 * float(null_hits.mean()), 2),
        "null_sd_pct": round(100 * float(null_hits.std(ddof=1)), 3),
        "days": int(len(null_hits)),
    }
    print(f"[置换对照] 真实命中 {res['permutation_null']['real_hit_pct']:.2f}%  "
          f"打乱 rest 后 {res['permutation_null']['null_hit_pct']:.2f}%"
          f"（日间 sd {res['permutation_null']['null_sd_pct']:.3f}pp）")

    # ---- 10. 延续/反转的价差：先日内算两组差，再对日序列 t ----
    def spread_by(key: str, min_n: int = 200) -> list[dict]:
        g = (df.filter(pl.col("fb") != 0)
             .group_by(["date", key])
             .agg([pl.col("rest").filter(pl.col("sb") > 0).mean().alias("up"),
                   pl.col("rest").filter(pl.col("sb") < 0).mean().alias("dn"),
                   pl.len().alias("n")])
             .filter(pl.col("n") >= min_n)
             .drop_nulls()
             .with_columns((pl.col("up") - pl.col("dn")).alias("spread")))
        out = []
        for (kv,), sub in g.group_by([key]):
            m, t, n = daily_t(sub["spread"])
            out.append({key: kv, "days": n, "spread_bp": round(m * BP, 1),
                        "t": round(t, 2)})
        return sorted(out, key=lambda r: -r["spread_bp"])

    res["spread_by_level"] = spread_by("level", 20)
    print("\n[延续 vs 反转] 同一阶层内 fb↑ 组减 fb↓ 组的 09:35 后收益")
    for r in res["spread_by_level"]:
        print(f"  {r['level']:10s} 价差 {r['spread_bp']:+7.1f}bp  t={r['t']:.2f}")

    # 按前一日成交额分位（流动性）再切一次
    def spread_liq(frame: pl.DataFrame) -> list[dict]:
        pa = (frame.filter(pl.col("fb") != 0)
              .with_columns(pl.col("p_amount").qcut(
                  5, labels=["A1", "A2", "A3", "A4", "A5"],
                  allow_duplicates=True).over("date").alias("liq"))
              .group_by(["date", "liq"])
              .agg([pl.col("rest").filter(pl.col("sb") > 0).mean().alias("up"),
                    pl.col("rest").filter(pl.col("sb") < 0).mean().alias("dn")])
              .drop_nulls()
              .with_columns((pl.col("up") - pl.col("dn")).alias("spread")))
        rows = []
        for (lv,), sub in pa.group_by(["liq"]):
            m, t, n = daily_t(sub["spread"])
            rows.append({"liq": lv, "days": n, "spread_bp": round(m * BP, 1),
                         "t": round(t, 2)})
        return sorted(rows, key=lambda r: r["liq"] or "")

    res["spread_by_liquidity"] = spread_liq(df)
    print("[延续 vs 反转] 按前一日成交额五分位")
    for r in res["spread_by_liquidity"]:
        print(f"  {r['liq']} 价差 {r['spread_bp']:+7.1f}bp  t={r['t']:.2f}")

    # ---- 11. 稳健性：剔除收盘涨跌停（涨停延续是买不到的） ----
    clean = df.filter(pl.col("i1").abs() < 0.095)
    res["robust_ex_limit"] = {
        "n": clean.height,
        "by_liquidity": spread_liq(clean),
        "by_level": None,
    }
    # level 版本在子样本上单独算
    g = (clean.filter(pl.col("fb") != 0)
         .group_by(["date", "level"])
         .agg([pl.col("rest").filter(pl.col("sb") > 0).mean().alias("up"),
               pl.col("rest").filter(pl.col("sb") < 0).mean().alias("dn"),
               pl.len().alias("n")])
         .filter(pl.col("n") >= 20).drop_nulls()
         .with_columns((pl.col("up") - pl.col("dn")).alias("spread")))
    rows = []
    for (lv,), sub in g.group_by(["level"]):
        m, t, n = daily_t(sub["spread"])
        rows.append({"level": lv, "days": n, "spread_bp": round(m * BP, 1),
                     "t": round(t, 2)})
    res["robust_ex_limit"]["by_level"] = sorted(rows, key=lambda r: -r["spread_bp"])
    print(f"\n[稳健性] 剔除收盘 |涨跌幅|≥9.5%（n={clean.height:,}），"
          f"09:35 后 fb↑ 减 fb↓ 的价差：")
    for r in res["robust_ex_limit"]["by_liquidity"]:
        print(f"  {r['liq']} 价差 {r['spread_bp']:+7.1f}bp  t={r['t']:.2f}")
    for r in res["robust_ex_limit"]["by_level"]:
        print(f"  {r['level']:10s} 价差 {r['spread_bp']:+7.1f}bp  t={r['t']:.2f}")

    out = ROOT / "analysis" / "_diag_first5_determines_day.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[wrote] {out}")


if __name__ == "__main__":
    main()
