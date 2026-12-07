"""早盘信息能不能把方向精度提上去？——09:35 已知特征 + 走前式回归

## 为什么不能只比 65.30%
`全天 = (1+fb)(1+rest) − 1`，fb 是全天的一段。任何"提高全天命中率"的做法，
都要先扣掉机械重叠。本脚本因此同时报三个基准：

- **B1 全天命中**（fb 符号 = 收盘符号）
- **B2 09:35 后命中**（fb 符号 = rest 符号）
- **B3 常数预测"反转"**（永远猜 rest 与 fb 反号）—— 模型要赢的是 B3，不是 50%。

## 特征（全部 09:35 可得）
fb 首根 bar 收益 · gap 竞价缺口 · mkt_fb 当日全市场 fb 等权均值 · rel_fb 个股减大盘 ·
pamt_r 前一日放量比 · p_turn 前一日换手 · r5/r20 前 5/20 日累计（(1+gap)(1+i1) 链接）·
dd20 距 20 日高点（**用 T-1 收盘**）· lvl 阶层（**用 T-1**，当日的 level 含未来信息）·
fb_sh 首根成交额/前一日全天 · fb_rng 首根振幅。

**原始列一律保留，秩列加 `_r` 后缀**——早期版本把 fb 覆盖成秩，导致"全天命中 98%"
这种假读数（`sign(秩)` 被当成了方向）。

## 样本
剔除：nbar<47、|i1|>31%、|fb|>31%、**r20 缺失（上市不足 21 日）**。次新无涨跌停，
会让 Q5 全是"上市首日涨 44%"，与早盘信息无关。

## 跑法
    backend/.venv/Scripts/python.exe analysis/_diag_first5_precision.py
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "_probe_t0"
BP = 1e4
COST_BP = 12.0

RAW = ["fb", "gap_d", "mkt_fb", "rel_fb", "pamt_r", "p_turn_p",
       "r5", "r20", "dd20", "lvl", "fb_sh", "fb_rng"]
FEATS = [f + "_r" for f in RAW if f != "mkt_fb"] + ["mkt_fb_r"]


def build() -> pl.DataFrame:
    fb = pl.read_parquet(OUT / "first_bar.parquet")
    pan = pl.read_parquet(OUT / "panel.parquet",
                          columns=["symbol", "date", "i1", "nbar", "level",
                                   "p_amount", "p_turn"])
    gap = pl.read_parquet(OUT / "panel_daily_gap.parquet").select(
        ["symbol", "date", "gap_d", "amount"])
    extra = pl.read_parquet(OUT / "fb_extra.parquet")

    df = (fb.join(pan, on=["symbol", "date"], how="inner")
            .join(gap, on=["symbol", "date"], how="left")
            .join(extra, on=["symbol", "date"], how="left")
            .filter(pl.col("nbar") >= 47,
                    pl.col("i1").abs() <= 0.31,
                    pl.col("fb").abs() <= 0.31)
            .sort(["symbol", "date"]))

    df = df.with_columns([
        ((1 + pl.col("i1")) / (1 + pl.col("fb")) - 1).alias("rest"),
        ((1 + pl.col("gap_d").fill_null(0)) * (1 + pl.col("i1")) - 1).alias("dr"),
        # panel 里的 p_amount / p_turn 是**当日**成交额与换手在同日的横截面分位
        # （rank over date），名字带 p_ 但含当日信息，必须回退一天才能用
        pl.col("p_amount").shift(1).over("symbol").alias("pamt_r"),
        pl.col("p_turn").shift(1).over("symbol").alias("p_turn_p"),
        pl.col("amount").shift(1).over("symbol").alias("prev_amt"),
    ])
    df = df.with_columns([
        pl.col("dr").log1p().rolling_sum(5).over("symbol").shift(1).over("symbol").alias("_l5"),
        pl.col("dr").log1p().rolling_sum(20).over("symbol").shift(1).over("symbol").alias("_l20"),
        pl.col("dr").log1p().cum_sum().over("symbol").alias("_cum"),
    ]).with_columns([
        pl.col("_l5").exp().sub(1).alias("r5"),
        pl.col("_l20").exp().sub(1).alias("r20"),
        # dd20 用 T-1 收盘，分母是 T-1 往前 20 日的最高
        (pl.col("_cum").shift(1).over("symbol").exp()
         / pl.col("_cum").exp().rolling_max(20).over("symbol").shift(1).over("symbol")
         - 1).alias("dd20"),
    ])

    df = df.with_columns([
        pl.col("fb").mean().over("date").alias("mkt_fb"),
        (pl.col("fb_amt") / pl.col("prev_amt").clip(lower_bound=1e6)).alias("fb_sh"),
        # level 是当日算出的阶层，必须回退一天
        pl.col("level").shift(1).over("symbol")
          .replace_strict({"silent": 0, "background": 1, "active": 2, "core": 3},
                          default=1).alias("lvl"),
    ]).with_columns(
        (pl.col("fb") - pl.col("mkt_fb")).alias("rel_fb")
    )

    # 次新：r20 缺失（<21 个交易日）直接剔除，避免无涨跌停样本污染尾部
    df = df.filter(pl.col("r20").is_not_null(), pl.col("r5").is_not_null())

    df = df.with_columns([
        (pl.col(f).rank("average").over("date") / pl.len().over("date") - 0.5
         ).fill_null(0.0).alias(f + "_r") for f in RAW if f != "mkt_fb"
    ]).with_columns(
        ((pl.col("mkt_fb") - pl.col("mkt_fb").mean()) / pl.col("mkt_fb").std()
         ).alias("mkt_fb_r")
    )
    return df


def ols_fit(X: np.ndarray, y: np.ndarray) -> np.ndarray:
    A = np.column_stack([np.ones(len(X)), X])
    return np.linalg.lstsq(A, y, rcond=None)[0]


def ols_pred(beta: np.ndarray, X: np.ndarray) -> np.ndarray:
    return beta[0] + X @ beta[1:]


def daily_t(v: np.ndarray) -> tuple[float, float, int]:
    v = np.asarray(v, float)
    if len(v) < 20:
        return float("nan"), float("nan"), len(v)
    return v.mean(), v.mean() / (v.std(ddof=1) / np.sqrt(len(v))), len(v)


def evaluate(sub: pl.DataFrame, pred: np.ndarray, tag: str) -> dict:
    d = sub.with_columns(pl.Series("pred", pred))
    out = {"tag": tag, "n": d.height, "days": d["date"].n_unique()}
    out["r2"] = float(1 - ((d["rest"] - d["pred"]) ** 2).sum()
                      / ((d["rest"] - d["rest"].mean()) ** 2).sum())
    d = d.with_columns((pl.col("rest") - pl.col("rest").mean().over("date")).alias("rx"))
    hr = (d["pred"].sign() == d["rx"].sign()).cast(pl.Float64)
    hd = ((d["fb"] + d["pred"]).sign() == d["i1"].sign()).cast(pl.Float64)
    br = (d["rest"].sign() != d["fb"].sign()).cast(pl.Float64)   # 绝对方向：常数"反转"
    bd = (d["fb"].sign() == d["i1"].sign()).cast(pl.Float64)     # 机械
    g = (d.select([pl.col("date"), hr.alias("hr"), hd.alias("hd"),
                   br.alias("br"), bd.alias("bd")])
         .group_by("date").agg([pl.col(c).mean() for c in ["hr", "hd", "br", "bd"]])
         .sort("date"))
    for k, name in [("hr", "hit_rest"), ("hd", "hit_day"),
                    ("br", "base_rest"), ("bd", "base_day")]:
        m, t, _ = daily_t(g[k].to_numpy())
        out[name] = round(100 * m, 2)
        out[name + "_t"] = round(t, 2)

    d = d.with_columns(
        (pl.col("pred").rank("average").over("date") / pl.len().over("date") * 5)
        .ceil().clip(1, 5).cast(pl.Int32).alias("q"))
    rows = []
    for q in [1, 2, 3, 4, 5]:
        s = d.filter(pl.col("q") == q)
        gg = s.group_by("date").agg(pl.col("rest").mean()).sort("date")
        m, t, n = daily_t(gg["rest"].to_numpy())
        rows.append({"q": f"Q{q}", "n": s.height,
                     "rest_bp": round(m * BP, 1),
                     "median_bp": round(float(s["rest"].median()) * BP, 1),
                     "t": round(t, 2)})
    out["quintiles"] = rows
    out["spread_bp"] = round(rows[-1]["rest_bp"] - rows[0]["rest_bp"], 1)
    sp = (d.filter(pl.col("q").is_in([5, 1]))
            .group_by(["date", "q"]).agg(pl.col("rest").mean().alias("rm"))
            .pivot(on="q", index="date", values="rm").drop_nulls())
    if sp.height > 20:
        m, t, n = daily_t((sp["5"] - sp["1"]).to_numpy())
        out["spread_t"] = round(t, 2)
    return out


def main() -> None:
    df = build()
    res: dict = {"sample": {"stock_days": df.height, "days": df["date"].n_unique(),
                            "symbols": df["symbol"].n_unique(),
                            "start": df["date"].min(), "end": df["date"].max()}}
    print(f"[sample] {df.height:,} / {df['date'].n_unique()} 天 / "
          f"{df['symbol'].n_unique()} 只  {df['date'].min()}..{df['date'].max()}")

    # 横截面口径：先减去当日等权均值，避免"预测无条件均值的符号"这种伪任务
    df = df.with_columns((pl.col("rest") - pl.col("rest").mean().over("date")).alias("rest_x"))
    y = np.clip(df["rest_x"].to_numpy(), *np.percentile(df["rest_x"].to_numpy(), [0.5, 99.5]))
    df = df.with_columns(pl.Series("y", y))

    train_m = df["date"] < "2026-01-01"
    test_m = ~train_m
    ytr = df.filter(train_m)["y"].to_numpy()
    Xtr = df.filter(train_m).select(FEATS).to_numpy()
    beta = ols_fit(Xtr, ytr)
    res["beta"] = {f: round(float(b) * BP, 2) for f, b in zip(FEATS, beta[1:])}
    print("[beta bp / 1 个秩单位] " + "  ".join(f"{k}={v:+.1f}" for k, v in res["beta"].items()))

    b1 = ols_fit(df.filter(train_m).select(["fb_r"]).to_numpy(), ytr)
    for tag, cols, bb in [("fb_only", ["fb_r"], b1), ("all", FEATS, beta)]:
        sub = df.filter(test_m)
        r = evaluate(sub, ols_pred(bb, sub.select(cols).to_numpy()), tag)
        res[tag] = r
        print(f"\n[{tag}] 样本外 {r['n']:,} 行 / {r['days']} 天  R²={r['r2']:.5f}")
        print(f"  相对方向命中 {r['hit_rest']:.2f}%  (横截面五五开=50%)  "
              f"| 绝对方向常数反转 {r['base_rest']:.2f}%")
        print(f"  全天命中   {r['hit_day']:.2f}%  (机械基准 {r['base_day']:.2f}%)")
        print("  五分位 rest(均值/中位): " + "  ".join(
            f"{q['q']}={q['rest_bp']:+.0f}/{q['median_bp']:+.0f}" for q in r["quintiles"]))
        print(f"  Q5−Q1 = {r['spread_bp']:+.1f}bp  t={r.get('spread_t')}  "
              f"扣成本后 {r['spread_bp'] - COST_BP:+.1f}bp")

    print("\n[逐季走前]")
    qcol = (pl.col("date").str.slice(0, 4) + "Q"
            + ((pl.col("date").str.slice(5, 2).cast(pl.Int32) - 1) // 3 + 1).cast(pl.String))
    df = df.with_columns(qcol.alias("q4"))
    rows = []
    for q in ["2025Q1", "2025Q2", "2025Q3", "2025Q4",
              "2026Q1", "2026Q2", "2026Q3", "2026Q4"]:
        tr, te = df.filter(pl.col("q4") < q), df.filter(pl.col("q4") == q)
        if tr.height < 50_000 or te.height < 5_000:
            continue
        bb = ols_fit(tr.select(FEATS).to_numpy(), tr["y"].to_numpy())
        pr = ols_pred(bb, te.select(FEATS).to_numpy())
        rest, fb_ = te["rest"].to_numpy(), te["fb"].to_numpy()
        i1_ = (1 + fb_) * (1 + rest) - 1
        rx_i = rest - rest.mean()
        hr = np.mean(np.sign(pr) == np.sign(rx_i))
        br = np.mean(np.sign(rest) != np.sign(fb_))
        hd = np.mean(np.sign(fb_ + pr) == np.sign(i1_))
        bd = np.mean(np.sign(fb_) == np.sign(i1_))
        rows.append({"quarter": q, "n": te.height,
                     "hit_rest": round(100 * float(hr), 2),
                     "base_rest": round(100 * float(br), 2),
                     "hit_day": round(100 * float(hd), 2),
                     "base_day": round(100 * float(bd), 2)})
        print(f"  {q} n={te.height:>7,}  09:35后 {100*hr:5.2f}%(基准{100*br:5.2f}%)  "
              f"全天 {100*hd:5.2f}%(机械{100*bd:5.2f}%)")
    res["walk_forward"] = rows

    out = ROOT / "analysis" / "_diag_first5_precision.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[wrote] {out}")


if __name__ == "__main__":
    main()
