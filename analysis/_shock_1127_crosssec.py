"""2026-11-27 冲击日的横截面解剖：这一天到底有多少是「超跌反弹」？

背景
----
docs/shock-2026-11-27-narratives.md 要回答的是「二手叙事里哪几条能被数据接住」。
其中「超跌反弹」是最流行也最含糊的一条：它既可以是原因（跌多了所以弹），
也可以是结果（弹了所以看起来像超跌反弹）。区分办法只有一个——
看 11-27 当天的横截面：如果涨幅主要由「前期跌得多」解释，那这一天的钱
是均值回归的钱；解释不掉的部分，才是政策与海外消息的钱。

口径
----
- 数据：data/kline_daily 月分区（原始价）。11-27 全市场 5,576 只。
- 前期收益：ret20_pre = close(11-26) / close(11-26 往前第 20 个交易日) - 1。
  **不含 11-27 当天**，避免「涨了所以前期收益高」的同义反复。
- 波动：ret20_pre 窗口内的日收益标准差。
- 规模代理：11-26 成交额对数（无流通市值列，用成交额代替，已在正文标注）。
- 涨停：按板块前缀取 10/20/30cm，|ret - limit| < 0.25pp 且 close == high。
  ST（5cm）会漏，量小，正文标注。
- 回归：标准化 OLS + HC0 稳健标准误；被解释变量为 11-27 收益率（pp）。

输出：analysis/_shock_1127_crosssec.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(r"D:/DSH/tick-stock-panel")
DAILY = ROOT / "data" / "kline_daily"
OUT = ROOT / "analysis" / "_shock_1127_crosssec.json"
SHOCK = "2026-11-27"


def load_months(months: list[str]) -> pl.DataFrame:
    """月分区（2026-11）与日分区（2026-08-03 …）混存，两种都要读。"""
    frames = []
    for m in months:
        for pat in (f"date={m}", f"date={m}-*"):
            for d in sorted(DAILY.glob(pat)):
                p = d / "part.parquet"
                if p.exists():
                    frames.append(
                        pl.read_parquet(p, columns=["symbol", "date", "high", "close", "amount"])
                    )
    return pl.concat(frames).sort(["symbol", "date"])


def board_limit(sym: str) -> float:
    code = sym.split(".")[0]
    if code.startswith(("300", "301", "688", "689")):
        return 0.20
    if code.startswith(("4", "8", "920")):
        return 0.30
    return 0.10


def ols_hc0(y: np.ndarray, X: np.ndarray) -> dict:
    X = np.column_stack([np.ones(len(X)), X])
    XtX_inv = np.linalg.pinv(X.T @ X)
    beta = XtX_inv @ (X.T @ y)
    resid = y - X @ beta
    n, k = X.shape
    meat = (X * resid[:, None] ** 2).T @ X
    cov = XtX_inv @ meat @ XtX_inv * (n / (n - k))
    se = np.sqrt(np.diag(cov))
    ss_tot = float(((y - y.mean()) ** 2).sum())
    ss_res = float((resid ** 2).sum())
    return {
        "beta": beta.tolist(),
        "t": (beta / se).tolist(),
        "r2": 1 - ss_res / ss_tot if ss_tot else None,
        "n": int(n),
    }


def main() -> None:
    df = load_months(["2026-08", "2026-09", "2026-10", "2026-11"])
    df = df.with_columns(
        pl.col("close").shift(1).over("symbol").alias("prev_close"),
        pl.col("close").shift(21).over("symbol").alias("close_21"),
        pl.col("amount").shift(1).over("symbol").alias("amt_prev"),
    )
    df = df.with_columns(
        (pl.col("close") / pl.col("prev_close") - 1).alias("ret"),
    )
    df = df.with_columns(
        pl.col("ret").rolling_std(20).over("symbol").shift(1).alias("vol20_pre"),
        (pl.col("prev_close") / pl.col("close_21") - 1).alias("ret20_pre"),
    )

    day = df.filter(pl.col("date") == pl.date(2026, 11, 27)).filter(
        pl.col("ret").is_not_null()
        & pl.col("ret20_pre").is_not_null()
        & pl.col("vol20_pre").is_not_null()
        & (pl.col("prev_close") > 0)
    )
    day = day.with_columns(
        pl.col("symbol").map_elements(board_limit, return_dtype=pl.Float64).alias("limit_pct"),
        (pl.col("amt_prev").clip(1e5, None)).log().alias("ln_amt"),
    )
    day = day.with_columns(
        (
            ((pl.col("ret") - pl.col("limit_pct")).abs() < 0.0025)
            & ((pl.col("close") - pl.col("high")).abs() < 1e-6)
        ).alias("is_limit_up")
    )

    y = day["ret"].to_numpy() * 100
    feats = {
        "ret20_pre": day["ret20_pre"].to_numpy() * 100,
        "vol20_pre": day["vol20_pre"].to_numpy() * 100,
        "ln_amt": day["ln_amt"].to_numpy(),
    }
    # 标准化，便于比较系数
    Z = np.column_stack([(v - v.mean()) / v.std() for v in feats.values()])
    reg = ols_hc0(y, Z)

    # 分组：按前期 20 日收益五分位
    q = day.with_columns(
        pl.col("ret20_pre").qcut(5, labels=[f"Q{i}" for i in range(1, 6)]).alias("bucket")
    )
    buckets = (
        q.group_by("bucket")
        .agg(
            pl.len().alias("n"),
            (pl.col("ret20_pre") * 100).median().alias("ret20_med_pct"),
            (pl.col("ret") * 100).median().alias("ret_1127_med_pct"),
            (pl.col("ret") * 100).mean().alias("ret_1127_mean_pct"),
            pl.col("is_limit_up").mean().alias("limit_up_share"),
        )
        .sort("bucket")
    )

    # 残差：机械项（前期跌幅/波动/规模）解释不掉的部分，才是「消息的钱」
    Xd = np.column_stack([np.ones(len(Z)), Z])
    beta_full = np.linalg.pinv(Xd.T @ Xd) @ (Xd.T @ y)
    resid = y - Xd @ beta_full
    names = pl.read_parquet(ROOT / "data" / "instruments" / "instruments.parquet").select(
        ["symbol", "name"]
    )
    rk = (
        day.select(["symbol", "ret"])
        .with_columns(
            pl.Series("resid_pp", resid),
            (pl.col("ret") * 100).alias("ret_pct"),
        )
    )
    # 按板块看残差（688/300 成长 vs 主板）
    board = (
        rk.with_columns(
            pl.when(pl.col("symbol").str.contains(r"^(688|689)"))
            .then(pl.lit("科创板"))
            .when(pl.col("symbol").str.contains(r"^(300|301)"))
            .then(pl.lit("创业板"))
            .when(pl.col("symbol").str.contains(r"^(4|8|920)"))
            .then(pl.lit("北交所"))
            .otherwise(pl.lit("主板"))
            .alias("board")
        )
        .group_by("board")
        .agg(
            pl.len().alias("n"),
            pl.col("resid_pp").median().alias("resid_med"),
            pl.col("ret_pct").median().alias("ret_med"),
        )
        .sort("resid_med", descending=True)
    )
    top = (
        rk.sort("resid_pp", descending=True).head(12).join(names, on="symbol", how="left")
    )
    bot = rk.sort("resid_pp").head(12).join(names, on="symbol", how="left")
    spearman = day.select(
        pl.corr("ret", "ret20_pre", method="spearman").alias("rho_ret_vs_pre20")
    )["rho_ret_vs_pre20"][0]

    lim = day.filter(pl.col("is_limit_up"))
    out = {
        "shock_date": SHOCK,
        "n": int(day.height),
        "market": {
            "ret_median_pct": round(float(day["ret"].median() * 100), 2),
            "ret_mean_pct": round(float(day["ret"].mean() * 100), 2),
            "up_share": round(float((day["ret"] > 0).mean()), 4),
            "limit_up_n": int(lim.height),
            # 注意：这里不是「站上 MA20 占比」，而是「前 20 日收益为正的占比」
            "share_positive_20d_ret": round(float((day["ret20_pre"] > 0).mean()), 4),
            "share_ret20_below_minus20pct": round(float((day["ret20_pre"] < -0.20).mean()), 4),
        },
        "residual_after_mechanics": {
            "note": "残差 = 11-27 收益 − 三项机械特征的线性预测；单位 pp",
            "resid_std_pp": round(float(np.std(resid)), 2),
            "resid_median_by_board": board.with_columns(
                pl.col("resid_med").round(2), pl.col("ret_med").round(2)
            ).to_dicts(),
            "top_resid": top.select(
                ["symbol", "name", "ret_pct", "resid_pp"]
            ).with_columns(pl.col("ret_pct").round(2), pl.col("resid_pp").round(2)).to_dicts(),
            "bottom_resid": bot.select(
                ["symbol", "name", "ret_pct", "resid_pp"]
            ).with_columns(pl.col("ret_pct").round(2), pl.col("resid_pp").round(2)).to_dicts(),
        },
        "regression_1127_ret_on_pre_features": {
            "y": "ret_1127_pct",
            "x": list(feats.keys()),
            "coef_std": [round(b, 3) for b in reg["beta"][1:]],
            "t": [round(t, 2) for t in reg["t"][1:]],
            "r2": round(reg["r2"], 4),
            "n": reg["n"],
        },
        "quintile_by_ret20_pre": buckets.to_dicts(),
        "spearman_ret_vs_ret20_pre": round(float(spearman), 3),
        "limit_up_profile": {
            "n": int(lim.height),
            "ret20_pre_median_pct": round(float(lim["ret20_pre"].median() * 100), 2),
            "ret20_pre_median_all_pct": round(float(day["ret20_pre"].median() * 100), 2),
            "amt_prev_median_yi": round(float(lim["amt_prev"].median() / 1e8), 2),
            "amt_prev_median_all_yi": round(float(day["amt_prev"].median() / 1e8), 2),
        },
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
