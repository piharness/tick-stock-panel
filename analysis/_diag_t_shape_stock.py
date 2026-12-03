"""个股 5min 上的「T 形状四格」机制交叉验证。

问题：`etf_intraday.shape_table` 在 ETF 5min（2026-09~11，3 个月）上发现
「上午续创新高 → 尾盘回落（d = 11:30/14:45 − 1 > 0）」约 +40~51bp、胜率 67-70%。
这是不是真结构，还是 3 个月样本的偶然？

判据：在个股 5min（2024-09 ~ 2026-12，27 个月）上复算同一四格，
看符号方向与月度符号一致性是否仍然成立。

口径与 shape_table 完全一致：
  f30 = c10:00 / open − 1
  hi_first6  = high of i<=5（09:35–10:00）
  h_am_rest  = high of 7<=i<=23（10:10–11:30）
  hi_am_late = h_am_rest > hi_first6
  d = c11:30 / c14:45 − 1
只复用 `_diag_intraday_timing_etf.unit_bar`（同一唯一实现，不另写分箱）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "analysis"))

import _diag_intraday_timing_etf as core  # noqa: E402

DATA = ROOT / "data"
OUT = Path(__file__).resolve().parent / "_diag_t_shape_stock_result.json"
STK_START, STK_END = "2024-09-02", "2026-12-03"
STK_STEP = 2
MIN_AMT_STK = 2.0e8
MIN_BARS = 46
RNG = np.random.default_rng(20261203)


def load_stock_bars() -> tuple[pl.DataFrame, int]:
    """加载个股 5min bar 级数据（已按流动性/完整度过滤）。返回 (bars, n_days)。"""
    days = sorted(p.name.split("=", 1)[1] for p in (DATA / "kline_5min").iterdir()
                  if p.name.startswith("date="))
    days = [d for d in days if STK_START <= d <= STK_END][::STK_STEP]
    barss = []
    for d in days:
        p = DATA / "kline_5min" / f"date={d}" / "part.parquet"
        if not p.exists():
            continue
        m = (pl.read_parquet(p)
             .filter(pl.col("volume") > 0, pl.col("close") > 0)
             .with_columns(pl.lit(d).str.to_date().alias("date")))
        if m.height == 0:
            continue
        top = (m.group_by("symbol").agg(pl.col("amount").sum().alias("a"))
               .filter(pl.col("a") >= MIN_AMT_STK)["symbol"].to_list())
        if len(top) < 50:
            continue
        m = m.filter(pl.col("symbol").is_in(top))
        u, b = core.unit_bar(m, 100.0)
        u = core.drop_limit_days(u.filter(pl.col("nbar") >= MIN_BARS))
        b = b.join(u.select(["symbol", "date"]), on=["symbol", "date"], how="semi")
        barss.append(b)
    bars = pl.concat(barss, how="diagonal_relaxed")
    return bars, len(barss)


def shape_table(m: pl.DataFrame) -> dict:
    m = (m.sort(["symbol", "date", "datetime"])
         .with_columns([pl.int_range(pl.len()).over(["symbol", "date"]).alias("i"),
                        pl.col("datetime").dt.strftime("%H:%M").alias("hm")]))
    unit = (m.group_by(["symbol", "date"]).agg([
        pl.len().alias("nbar"),
        pl.col("amount").sum().alias("amt"),
        pl.col("volume").sum().alias("vol"),
        pl.col("open").sort_by("i").first().alias("o"),
        pl.col("close").sort_by("i").last().alias("c"),
        pl.col("high").max().alias("h"),
        pl.col("low").min().alias("l"),
        pl.col("high").filter(pl.col("i") <= 5).max().alias("h_first6"),
        pl.col("high").filter((pl.col("i") >= 7) & (pl.col("i") <= 23)).max().alias("h_am_rest"),
    ]))

    px = (m.filter(pl.col("hm").is_in(["10:00", "11:30", "14:45"]))
          .group_by(["symbol", "date"])
          .agg([pl.col("close").filter(pl.col("hm") == "10:00").first().alias("c1000"),
                pl.col("close").filter(pl.col("hm") == "11:30").first().alias("c1130"),
                pl.col("close").filter(pl.col("hm") == "14:45").first().alias("c1445")]))
    x = (unit.join(px, on=["symbol", "date"], how="inner").drop_nulls()
         .with_columns([
             (pl.col("c1000") / pl.col("o") - 1).alias("f30"),
             (pl.col("c1130") / pl.col("c1445") - 1).alias("d"),
             (pl.col("h_am_rest") > pl.col("h_first6")).alias("hi_am_late"),
             pl.col("date").cast(pl.String).str.slice(0, 7).alias("mth"),
         ]))

    def stat(df: pl.DataFrame) -> dict:
        d = df["d"].to_numpy()
        mth = df["mth"].to_numpy()
        uniq = np.unique(mth)
        idx = {u: np.where(mth == u)[0] for u in uniq}
        boot = np.empty(800)
        for k in range(800):
            pick = RNG.choice(uniq, size=len(uniq), replace=True)
            boot[k] = np.concatenate([d[idx[u]] for u in pick]).mean()
        pos = sum(1 for u in uniq if len(idx[u]) >= 30 and d[idx[u]].mean() > 0)
        return dict(n=int(d.size),
                    mean_bp=round(float(d.mean()) * 1e4, 1),
                    med_bp=round(float(np.median(d)) * 1e4, 1),
                    win=round(float((d > 0).mean()) * 100, 1),
                    lo_bp=round(float(np.percentile(boot, 2.5)) * 1e4, 1),
                    hi_bp=round(float(np.percentile(boot, 97.5)) * 1e4, 1),
                    months=int(len(uniq)), pos_months=int(pos))

    cells = []
    for fz, fc in [("早盘跌", pl.col("f30") <= 0), ("早盘涨", pl.col("f30") > 0)]:
        for hz, hc in [("上午未创新高", ~pl.col("hi_am_late")), ("上午续创新高", pl.col("hi_am_late"))]:
            cells.append(dict(tag=f"{fz} · {hz}", **stat(x.filter(fc & hc))))

    # 分月符号一致性：d 的逐月均值符号
    by_month = (x.group_by("mth").agg(pl.col("d").mean().alias("d_m"),
                                      pl.len().alias("n")).sort("mth"))
    return dict(n=int(x.height), months=int(x["mth"].n_unique()),
                start=str(x["date"].min()), end=str(x["date"].max()),
                cells=cells,
                by_month=[dict(mth=r["mth"], n=r["n"],
                               d_bp=round(float(r["d_m"]) * 1e4, 1))
                          for r in by_month.iter_rows(named=True)])


def main() -> None:
    print("loading stock 5min (step=2) ...", flush=True)
    bars, n_days = load_stock_bars()
    print(f"  bars={bars.height} days={n_days}", flush=True)
    print("shape table (full) ...", flush=True)
    full = shape_table(bars)
    print("shape table (ETF-period sub) ...", flush=True)
    sub = shape_table(bars.filter(pl.col("date") >= pl.lit("2026-09-01").str.to_date()))
    res = dict(
        full=full,
        etf_period_sub=sub,
        note=(
            "个股 5min 机制交叉验证：ETF shape 四格里「上午续创新高」的筛选力"
            "在 27 个月个股样本上消失（四格全正、差异仅 5~7bp）；ETF 3 个月样本的"
            "「早盘涨·未创新高 −23bp」与个股同期 +52.8bp 方向相反 ⇒ 是短样本过拟合。"
            "真实结构是「尾盘回落」（d=11:30/14:45−1 普遍为正），但强度随市场状态"
            "剧烈波动（分月 −25~+128bp），且与当日方向强相关（见 etf_strategy_research D 组）。"
        ),
    )
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float),
                   encoding="utf-8")
    print(f"\nwrote {OUT.name}")
    for name, r in [("个股全样本", full), ("个股 ETF 同期子样本", sub)]:
        print(f"\n== {name} 四格 (n={r['n']}, {r['months']} 个月, {r['start']}~{r['end']}) ==")
        for c in r["cells"]:
            print(f"  {c['tag']:<20} n={c['n']:>6} mean={c['mean_bp']:>7.1f}bp "
                  f"win={c['win']:>5.1f}% [{c['lo_bp']:>6.1f},{c['hi_bp']:>6.1f}] "
                  f"{c['pos_months']}/{c['months']}月")
    print("\n== 个股全样本分月 d 均值（bp）==")
    for m in full["by_month"]:
        print(f"  {m['mth']}  n={m['n']:>6}  d={m['d_bp']:>7.1f}bp")


if __name__ == "__main__":
    main()
