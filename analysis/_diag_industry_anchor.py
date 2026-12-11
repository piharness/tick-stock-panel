"""行业回归锚的量化：哪些行业的「跌 20%」是机会，哪些是半山腰。

v2 的教训是「筛选在周期类改善、在主题类恶化」，但只测了 4 只 ETF、13 个月。
本脚本用 2005-2026 的个股日线 + 同花顺行业分类，把「回归锚」做成可判别的量。

方法：
  1. 按同花顺二级行业合成等权指数（每日中位收益累乘），得到行业日线。
  2. 对每个行业，找「从 250 日高点回撤 ≥20%」的入场日（要求剩余 ≥250 个交易日）。
  3. 统计入场后 60/120/250 日的收益分布。
  4. 回归锚判据：120 日收益中位 > 0 且 正收益比例 ≥ 55%。

注意：行业分类是当前快照，历史个股有幸存者偏差；等权口径偏向小盘。
"""
from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STK = str(DATA / "kline_daily_enriched" / "date=*" / "part.parquet")
HY = str(DATA / "ext_data" / "ext_hy_ths" / "part.parquet")

MIN_STOCKS = 8          # 行业至少 8 只，避免小样本
DRAWDOWN = 0.20         # 从 250 日高点回撤 20%
HORIZONS = (60, 120, 250)


def build_industry_index() -> pd.DataFrame:
    con = duckdb.connect(config={"threads": 8})
    q = f"""
    with hy as (
      select symbol, split_part("所属同花顺行业", '-', 1) as l1,
             "所属同花顺行业" as l2
      from read_parquet('{HY}')
    )
    select k.date, hy.l1, hy.l2, k.change_pct
    from read_parquet('{STK}') k
    join hy on hy.symbol = k.symbol
    where k.amount > 0 and k.change_pct is not null
    """
    df = con.execute(q).df()
    con.close()
    df["date"] = pd.to_datetime(df["date"])

    # 二级行业：每日等权平均收益 → 累乘成指数（用 mean 而非 median：
    # median 会被「多数股票跑输」的长期负漂移拖累，把所有行业都压成无锚）
    g = df.groupby(["l2", "date"]).agg(
        avg_ret=("change_pct", "mean"),
        med_ret=("change_pct", "median"),
        n=("change_pct", "size"),
    ).reset_index()
    g = g[g.n >= MIN_STOCKS].sort_values(["l2", "date"])
    g["nav"] = g.groupby("l2").avg_ret.transform(lambda s: (1 + s).cumprod())

    # 全市场基准（同期等权平均）
    mkt = df.groupby("date").change_pct.mean().sort_index()
    mkt_nav = (1 + mkt).cumprod()
    g["mkt_nav"] = g.date.map(mkt_nav)
    return g


def regression_anchor(g: pd.DataFrame, start: str = "2005-01-01") -> pd.DataFrame:
    rows = []
    for ind, sub in g.groupby("l2"):
        sub = sub[sub.date >= pd.Timestamp(start)]
        s = sub.set_index("date")["nav"].sort_index()
        m = sub.set_index("date")["mkt_nav"].sort_index()
        if len(s) < 400:
            continue
        roll_max = s.rolling(250, min_periods=200).max()
        dd = s / roll_max - 1

        # 入场：回撤首次穿越 -20%（去重：60 日内只取一次）
        sig = (dd <= -DRAWDOWN)
        last = None
        entries = []
        for dt, flag in sig.items():
            if flag and (last is None or (dt - last).days > 60):
                entries.append(dt)
                last = dt

        vals = {h: [] for h in HORIZONS}
        exs = {h: [] for h in HORIZONS}
        idx = s.index
        for dt in entries:
            pos = idx.get_loc(dt)
            for h in HORIZONS:
                if pos + h < len(s):
                    r = s.iloc[pos + h] / s.iloc[pos] - 1
                    b = m.iloc[pos + h] / m.iloc[pos] - 1
                    vals[h].append(r)
                    exs[h].append(r - b)

        if len(entries) < 6:
            continue
        row = {"行业": ind, "入场次数": len(entries), "样本天数": len(s)}
        for h in HORIZONS:
            v = np.array(vals[h])
            e = np.array(exs[h])
            if len(v) >= 5:
                row[f"{h}日均值%"] = round(v.mean() * 100, 1)
                row[f"{h}日正收益%"] = round((v > 0).mean() * 100, 0)
                row[f"{h}日超额%"] = round(e.mean() * 100, 1)
                row[f"{h}日跑赢%"] = round((e > 0).mean() * 100, 0)
            else:
                for k in ("均值%", "正收益%", "超额%", "跑赢%"):
                    row[f"{h}日{k}"] = np.nan
        rows.append(row)
    return pd.DataFrame(rows)


def main() -> None:
    pd.set_option("display.width", 240)
    pd.set_option("display.max_rows", 200)

    g = build_industry_index()
    print(f"行业数 {g.l2.nunique()}  日期 {g.date.min().date()} ~ {g.date.max().date()}")

    for start, lab in [("2005-01-01", "2005-2026 全样本"),
                       ("2021-01-01", "2021-2026 近五年")]:
        res = regression_anchor(g, start)
        res = res.dropna(subset=["120日超额%"])
        # 有锚 = 跌 20% 后 120 日：绝对正收益概率过半，且相对市场有超额
        res["有锚"] = (res["120日超额%"] > 0) & (res["120日跑赢%"] >= 60)
        res = res.sort_values("120日超额%", ascending=False)

        print("\n" + "=" * 112)
        print(f"跌 20% 后 120 日（{lab}）· 等权平均合成 · 超额=行业−全市场")
        print("=" * 112)
        show = res[["行业", "入场次数", "120日均值%", "120日正收益%",
                    "120日超额%", "120日跑赢%", "有锚"]].head(25)
        print(show.to_string(index=False))

        n_anchor = int(res["有锚"].sum())
        print(f"\n  有锚行业 {n_anchor} / {len(res)}")
        if n_anchor:
            print("  有锚：" + "、".join(
                f"{r['行业']}({r['120日超额%']:+.1f}pp/{r['120日跑赢%']:.0f}%)"
                for _, r in res[res["有锚"]].head(12).iterrows()))
        print("  最差 8：" + "、".join(
            f"{r['行业']}({r['120日超额%']:+.1f}pp)"
            for _, r in res.tail(8).iterrows()))

        outdir = DATA / "research" / "national_team"
        res.to_parquet(outdir / f"industry_anchor_{start[:4]}.parquet", index=False)




if __name__ == "__main__":
    main()
