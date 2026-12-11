"""用 5 年指数数据重做「随机 T+1 vs 策略」——把结论从 13 个月的单 regime 里救出来。

为什么必须换数据集：
  ETF 日线只有 2025-11 ~ 2026-12（13 个月，且是下跌段）。
  在这个窗口里问「策略有没有正期望」，答案永远是负的，且在窗口内怎么调口径都改不了。
  这是样本的错，不是策略的错，也不是口径的错。

  指数日线有 5 年（2021-01 ~ 2026-12），跨越：
    2021 涨、2022 跌、2023 震荡、2024 涨、2025 涨、2026 跌。
  同一套规则放进去，才能看出「策略的符号由什么决定」。

同时修掉三个口径 bug：
  ① 池统一（与 ETF 版同口径：排除债/货币，振幅 1.5–7%）
  ② 报告平均持有天数，把「每笔期望」换算成「每持有日收益」——否则
     「持有 1 天」对比「持有到出清」是不可比的
  ③ 扣 0.01% 双边成本
"""
from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
IDX5Y = str(DATA / "index_daily_5y" / "symbol=*" / "part.parquet")

TARGET = 0.008
MAX_HOLD = 60
COST = 0.0001          # 双边万1
AMP_LO, AMP_HI = 1.5, 7.0
BOND = ["债", "短融", "日利", "添益", "国开", "政金", "信用", "货币", "现金", "国债", "转债"]


def load() -> pd.DataFrame:
    con = duckdb.connect(config={"threads": 8})
    df = con.execute(f"""
        select symbol, name, date, high, low, close
        from read_parquet('{IDX5Y}') order by symbol, date
    """).df()
    con.close()
    df["date"] = pd.to_datetime(df["date"])
    return df


def simulate(g: pd.DataFrame) -> dict:
    h, l, c = g["high"].values, g["low"].values, g["close"].values
    n = len(g)
    r1, s_ret, holds = [], [], []
    for i in range(n - 1):
        r1.append(c[i + 1] / c[i] - 1)
        tp = c[i] * (1 + TARGET)
        end = min(i + 1 + MAX_HOLD, n)
        hit = None
        for j in range(i + 1, end):
            if h[j] >= tp:
                hit = j
                break
        if hit is not None:
            s_ret.append(TARGET)
            holds.append(hit - i)
        else:
            s_ret.append(c[end - 1] / c[i] - 1)
            holds.append(end - 1 - i)
    return {"r1": r1, "s": s_ret, "hold": holds}


def main() -> None:
    pd.set_option("display.width", 220)
    raw = load()

    pool, excluded = [], {}
    for sym, g in raw.groupby("symbol", sort=False):
        g = g.sort_values("date")
        if len(g) < 500:
            excluded["样本短"] = excluded.get("样本短", 0) + 1
            continue
        name = g["name"].iloc[0]
        if not isinstance(name, str):
            excluded["无名"] = excluded.get("无名", 0) + 1
            continue
        if any(k in name for k in BOND):
            excluded["债券货币"] = excluded.get("债券货币", 0) + 1
            continue
        amp = float(((g.high - g.low) / g.close.shift(1)).dropna().median() * 100)
        if amp < AMP_LO:
            excluded["波动小"] = excluded.get("波动小", 0) + 1
            continue
        if amp > AMP_HI:
            excluded["波动极端"] = excluded.get("波动极端", 0) + 1
            continue
        g = g.copy()
        g["amp"] = amp
        pool.append(g)

    print("=" * 100)
    print(f"指数池：{len(pool)} 个（2021-01 ~ 2026-12，振幅 {AMP_LO}%–{AMP_HI}%）")
    print(f"排除：{excluded}")
    print("=" * 100)

    allr = {"r1": [], "s": [], "hold": [], "year": [], "sym": []}
    for g in pool:
        sim = simulate(g)
        yr = g["date"].dt.year.values[:-1] if len(g) > 1 else np.array([])
        for k in ("r1", "s", "hold"):
            allr[k].extend(sim[k])
        allr["year"].extend(yr[: len(sim["r1"])])
        allr["sym"].extend([g["symbol"].iloc[0]] * len(sim["r1"]))

    df = pd.DataFrame(allr)
    # 扣成本
    df["r1_net"] = df["r1"] - COST
    df["s_net"] = df["s"] - COST

    print("\n" + "=" * 100)
    print("全样本（5 年，跨 6 个年度）")
    print("=" * 100)
    for col, lab in [("r1_net", "R1 随机 T+1（收盘→次日收盘）"), ("s_net", "S 策略（0.8%，60日上限）")]:
        a = df[col].values
        print(f"  {lab:34s} n={len(a):7d}  均值={a.mean()*100:+.3f}%  "
              f"中位={np.median(a)*100:+.3f}%  胜率={(a>0).mean()*100:.1f}%  "
              f"最差={a.min()*100:.1f}%")
    print(f"\n  策略平均持有天数 = {df['hold'].mean():.2f} 天"
          f"（中位 {np.median(df['hold']):.0f} 天）")
    print(f"  每持有日收益：随机 {df['r1_net'].mean()/1*100:+.4f}%/天  "
          f"策略 {df['s_net'].mean()/df['hold'].mean()*100:+.4f}%/天")

    print("\n" + "=" * 100)
    print("分年度：策略的符号是不是跟着市场走")
    print("=" * 100)
    y = df.groupby("year").agg(
        n=("r1_net", "size"),
        随机=("r1_net", "mean"),
        策略=("s_net", "mean"),
        持有天=("hold", "mean"),
    )
    y["随机%"] = (y["随机"] * 100).round(3)
    y["策略%"] = (y["策略"] * 100).round(3)
    y["差pp"] = (y["策略%"] - y["随机%"]).round(3)
    y["持有天"] = y["持有天"].round(2)
    # 该年市场方向（用池内指数中位年度收益代理）
    mkt = []
    for yr, sub in raw.groupby(raw["date"].dt.year):
        r = sub.pivot_table(index="date", columns="symbol", values="close")
        mkt.append({"year": yr, "市场%": round(float((r.iloc[-1] / r.iloc[0] - 1).median() * 100), 1)})
    mk = pd.DataFrame(mkt).set_index("year")
    y = y.join(mk, how="left")
    print(y[["n", "持有天", "市场%", "随机%", "策略%", "差pp"]].to_string())

    print("\n" + "=" * 100)
    print("把年份按「市场涨/跌」分组：策略的 edge 是不是只存在于上涨年")
    print("=" * 100)
    up = y[y["市场%"] > 0]
    dn = y[y["市场%"] <= 0]
    print(f"  上涨年 {list(up.index)}：随机 {up['随机%'].mean():+.3f}%  策略 {up['策略%'].mean():+.3f}%  "
          f"差 {up['差pp'].mean():+.3f}pp")
    print(f"  下跌年 {list(dn.index)}：随机 {dn['随机%'].mean():+.3f}%  策略 {dn['策略%'].mean():+.3f}%  "
          f"差 {dn['差pp'].mean():+.3f}pp")

    print("\n" + "=" * 100)
    print("样本外检验：2021–2024 选标的，2025–2026 检验")
    print("=" * 100)
    pe = df.groupby("sym").apply(
        lambda x: pd.Series({
            "in_s": x.loc[x.year <= 2024, "s_net"].mean(),
            "out_s": x.loc[x.year >= 2025, "s_net"].mean(),
            "amp": np.nan,
        }), include_groups=False).dropna(subset=["in_s", "out_s"])
    print(f"  可检验标的 {len(pe)} 个")
    print(f"  全样本 2025–2026 策略均值（不做任何选择）：{pe['out_s'].mean()*100:+.3f}%")
    for q in (0.5, 0.3, 0.2):
        thr = pe["in_s"].quantile(1 - q)
        sel = pe[pe["in_s"] >= thr]
        print(f"  按 2021–2024 表现取前 {int(q*100)}%（{len(sel)} 个）→ 2025–2026 均值 "
              f"{sel['out_s'].mean()*100:+.3f}%")
    print(f"  样本内/样本外相关系数：{pe['in_s'].corr(pe['out_s']):+.3f}")

    outdir = DATA / "research" / "national_team"
    df.to_parquet(outdir / "index_random_t1_5y.parquet", index=False)
    y.to_parquet(outdir / "index_random_t1_yearly.parquet")
    print(f"\n[saved] {outdir / 'index_random_t1_5y.parquet'}")


if __name__ == "__main__":
    main()
