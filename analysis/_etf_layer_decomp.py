"""钱在「主题之间」还是「主题之内」？—— 决定 /etf-lifecycle 该画哪一层。

上一步（_etf_shape_abs.py）结论：主题内去均值后，"距低点"对未来超额的信息塌到 0。
本步把它拆开：把 (date, theme) 聚成主题日收益，再问
  ① 主题层的 60 日动量能否预测主题层未来 20/60 日收益；
  ② 主题内的横截面离散度（同一天同主题里最贵与最便宜之差）有多大 ——
     这是「主题内选品」理论上限。
全部相对「同日所有主题均值」，非重叠 + 按月聚合给 t。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analysis"))
from etf_lifecycle import theme_of  # noqa: E402

DAILY = ROOT / "data" / "etf_lifecycle" / "daily.parquet"
META = ROOT / "data" / "instruments_etf" / "instruments_etf.parquet"
OUT = ROOT / "data" / ".scratch" / "regime_falsify" / "etf_layer.json"


def load() -> pl.DataFrame:
    meta = pl.read_parquet(META).with_columns(
        pl.col("name").map_elements(theme_of, return_dtype=pl.Utf8).alias("theme"))
    df = pl.read_parquet(DAILY).filter(pl.col("close") > 0).sort(["symbol", "date"])
    cnt = df.group_by("symbol").agg(pl.len().alias("n")).filter(pl.col("n") >= 500)
    df = df.join(cnt.select("symbol"), on="symbol").join(
        meta.select(["symbol", "theme"]), on="symbol", how="inner")
    df = df.with_columns([
        pl.col("close").shift(60).over("symbol").alias("c60"),
        pl.col("close").shift(-20).over("symbol").alias("c20"),
        pl.col("close").shift(-60).over("symbol").alias("c60f"),
    ])
    df = df.with_columns([
        (pl.col("close") / pl.col("c60") - 1).alias("mom"),
        (pl.col("c20") / pl.col("close") - 1).alias("f20"),
        (pl.col("c60f") / pl.col("close") - 1).alias("f60"),
        (pl.col("close") / pl.col("close").rolling_min(250, min_samples=250).over("symbol") - 1).alias("rev"),
    ])
    df = df.with_columns(pl.int_range(pl.len()).over("symbol").alias("i"))
    return df.filter((pl.col("i") % 20 == 0) & (pl.col("date") >= "2016-01-01")).drop_nulls(
        ["mom", "f20", "f60", "rev"])


def theme_daily(df: pl.DataFrame) -> pl.DataFrame:
    th = (df.group_by(["date", "theme"]).agg(
        pl.col("mom").mean().alias("t_mom"),
        pl.col("f20").mean().alias("t_f20"),
        pl.col("f60").mean().alias("t_f60"),
        pl.len().alias("n"),
        pl.col("f20").std().alias("disp20"),
    ).filter(pl.col("n") >= 3))
    return th.with_columns([
        (pl.col("t_f20") - pl.col("t_f20").mean().over("date")).alias("e20"),
        (pl.col("t_f60") - pl.col("t_f60").mean().over("date")).alias("e60"),
        (pl.col("t_mom") - pl.col("t_mom").mean().over("date")).alias("m_x"),
    ])


def stat(sub: pl.DataFrame, col: str) -> dict:
    if sub.height < 100:
        return {"n": int(sub.height), "bp": None, "t": None, "months": 0}
    m = (sub.with_columns(pl.col("date").str.slice(0, 7).alias("m"))
         .group_by("m").agg(pl.col(col).mean()).sort("m")[col].to_numpy())
    if len(m) < 4:
        return {"n": int(sub.height), "bp": None, "t": None, "months": len(m)}
    return {"n": int(sub.height), "bp": round(float(m.mean()) * 1e4, 1),
            "t": round(float(m.mean() / (m.std(ddof=1) / np.sqrt(len(m)))), 2), "months": len(m)}


def main() -> None:
    df = load()
    th = theme_daily(df)
    print(f"主题日样本 {th.height} 条，{th['theme'].n_unique()} 个主题，"
          f"{th['date'].min()} → {th['date'].max()}")

    nq = 4
    th = th.with_columns(
        (((pl.col("t_mom").rank("ordinal").over("date") - 1) * nq
          / pl.col("t_mom").count().over("date")).floor().cast(pl.Int32)).alias("q"))
    out = {"n_theme": int(th["theme"].n_unique()), "n_obs": int(th.height), "buckets": []}
    print("\n主题动量 → 主题未来超额（bp）")
    for k in range(nq):
        sub = th.filter(pl.col("q") == k)
        r20, r60 = stat(sub, "e20"), stat(sub, "e60")
        out["buckets"].append({"q": k, "mom_lo": round(float(sub["t_mom"].min()), 3),
                               "mom_hi": round(float(sub["t_mom"].max()), 3),
                               "e20": r20, "e60": r60})
        print(f"  Q{k} mom[{sub['t_mom'].min():+.1%},{sub['t_mom'].max():+.1%}] "
              f"20日 {r20['bp']}bp t={r20['t']} | 60日 {r60['bp']}bp t={r60['t']}")

    # 主题内离散度：同日同主题里 f20 的极差（top-bottom），即主题内选品的理论上限
    d = df.with_columns([
        pl.col("f20").rank("ordinal").over(["date", "theme"]).alias("k"),
        pl.col("f20").count().over(["date", "theme"]).alias("c"),
    ])
    hi = d.filter(pl.col("k") == pl.col("c")).group_by("date").agg(pl.col("f20").mean().alias("top"))
    lo = d.filter(pl.col("k") == 1).group_by("date").agg(pl.col("f20").mean().alias("bot"))
    sp = hi.join(lo, on="date").with_columns((pl.col("top") - pl.col("bot")).alias("spread"))
    m = sp.sort("date")["spread"].to_numpy()
    out["intra_theme_spread"] = {"bp": round(float(np.nanmean(m)) * 1e4, 1),
                                 "t": round(float(np.nanmean(m) / (np.nanstd(m, ddof=1) / np.sqrt(len(m)))), 1)}
    print(f"\n主题内「当日最强 − 最弱」的 20 日超额差不：{out['intra_theme_spread']['bp']}bp "
          f"(t={out['intra_theme_spread']['t']}, n={len(m)} 天)")
    print("  ↑ 这是主题内选品的理论上限（每天完美选中最强那只会拿到这个数）")

    # 同主题内选品用了 dist_from_low 能拿到多少
    dd = df.with_columns([
        pl.col("rev").rank("ordinal").over(["date", "theme"]).alias("rk"),
        pl.col("rev").count().over(["date", "theme"]).alias("cn"),
    ]).filter(pl.col("cn") >= 3)
    near = dd.filter(pl.col("rk") == 1).with_columns(
        (pl.col("f20") - pl.col("f20").mean().over("date")).alias("x"))
    far = dd.filter(pl.col("rk") == pl.col("cn")).with_columns(
        (pl.col("f20") - pl.col("f20").mean().over("date")).alias("x"))
    out["pick_by_dist_from_low"] = {"near_low": stat(near, "x"), "far_from_low": stat(far, "x")}
    print(f"\n同主题内「距低点最近」→ {out['pick_by_dist_from_low']['near_low']['bp']}bp "
          f"t={out['pick_by_dist_from_low']['near_low']['t']}；"
          f"「距低点最远」→ {out['pick_by_dist_from_low']['far_from_low']['bp']}bp "
          f"t={out['pick_by_dist_from_low']['far_from_low']['t']}")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
