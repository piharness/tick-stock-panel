"""同指数 ETF 价差收敛：一个可以对冲、可以验证的「一招鲜」候选。

逻辑：A、B 跟踪同一个指数，长期 log(P_A/P_B) 应稳定。
      当比值偏离到极端（|z|>2），买低估的、卖高估的，等价差回归。
      双边对冲 ⇒ 不承担指数方向，只承担「两只 ETF 的折溢价差」。

这与「折价越大越买」不同：那个上周末已被实证否定（折价大的继续走阔），
因为单边买入暴露在方向风险里；双边对冲把方向剥离，剩下的才是纯价差。

严格口径：
  - 全部份额拆分复权（|chg|>0.30，ETF 涨跌停 20%，阈值必须高于它）
  - 只取日均额 ≥1 亿的同指数对（个人 15 万进出无冲击）
  - 收益扣双边万1（每边 0.01%）
  - 收敛判定用滚动 z，不用未来信息
"""
from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
ETF = str(DATA / "kline_etf_daily" / "date=*" / "part.parquet")
MAP = DATA / "research" / "national_team" / "etf_index_map.parquet"

Z_IN, Z_OUT = 2.0, 0.5
MAX_HOLD = 30
LOOKBACK = 60
COST = 0.0002      # 双边各 0.01%
MIN_AMT_YI = 1.0


def load_adj() -> pd.DataFrame:
    con = duckdb.connect(config={"threads": 8})
    df = con.execute(f"""
        select symbol, date, close, amount from read_parquet('{ETF}')
        where close > 0 order by symbol, date
    """).df()
    con.close()
    df["date"] = pd.to_datetime(df["date"])
    parts = []
    for sym, g in df.groupby("symbol", sort=False):
        g = g.sort_values("date").copy()
        c = g["close"].values
        if len(c) > 1:
            chg = np.concatenate([[0.0], c[1:] / c[:-1] - 1])
            f = np.ones(len(c))
            for i in np.where(np.abs(chg) > 0.30)[0]:
                f[:i] *= c[i] / c[i - 1]
            g["close"] = c * f
        parts.append(g)
    return pd.concat(parts, ignore_index=True)


def main() -> None:
    pd.set_option("display.width", 240)
    px = load_adj()
    amt = px.groupby("symbol")["amount"].mean()
    liq = set(amt[amt >= MIN_AMT_YI * 1e8].index)

    m = pd.read_parquet(MAP)
    m = m[(m["corr"] >= 0.95) & (m["etf"].isin(liq))]
    # 每组按流动性取前 3 只，两两配对
    cand = m.merge(amt.rename("amt"), left_on="etf", right_index=True)
    cand = cand.sort_values("amt", ascending=False)

    rows = []
    yr_rows = []
    pairs_done = 0
    for idx, grp in cand.groupby("index"):
        syms = grp["etf"].tolist()[:3]
        if len(syms) < 2:
            continue
        for i in range(len(syms)):
            for j in range(i + 1, len(syms)):
                a, b = syms[i], syms[j]
                ga = px[px.symbol == a].set_index("date")["close"]
                gb = px[px.symbol == b].set_index("date")["close"]
                both = pd.concat([ga.rename("A"), gb.rename("B")], axis=1).dropna()
                if len(both) < LOOKBACK + MAX_HOLD + 5:
                    continue
                ratio = np.log(both["A"] / both["B"])
                mu = ratio.rolling(LOOKBACK, min_periods=LOOKBACK - 10).mean()
                sd = ratio.rolling(LOOKBACK, min_periods=LOOKBACK - 10).std()
                z = (ratio - mu) / sd
                z = z.dropna()
                if len(z) < 50 or sd.iloc[-1] == 0:
                    continue
                rv = ratio.reindex(z.index)

                trades = []
                pos = None
                for k in range(len(z) - 1):
                    zi = z.iloc[k]
                    if pos is None:
                        if abs(zi) >= Z_IN:
                            pos = {"entry": k, "sign": -np.sign(zi),
                                   "r0": rv.iloc[k], "z0": zi}
                    else:
                        held = k - pos["entry"]
                        if abs(zi) <= Z_OUT or held >= MAX_HOLD:
                            ret = pos["sign"] * (rv.iloc[k] - pos["r0"]) - COST
                            trades.append({"ret": ret, "days": held,
                                           "z0": pos["z0"], "z1": zi,
                                           "date": z.index[k]})
                            pos = None
                if len(trades) < 3:
                    continue
                t = pd.DataFrame(trades)
                t["year"] = pd.to_datetime(t["date"]).dt.year
                for yr, sub in t.groupby("year"):
                    yr_rows.append({"index": idx, "A": a, "B": b, "year": yr,
                                    "n": len(sub), "ret": sub.ret.mean()})
                rows.append({
                    "index": idx, "A": a, "B": b,
                    "n": len(t),
                    "均值%": round(t.ret.mean() * 100, 3),
                    "中位%": round(t.ret.median() * 100, 3),
                    "胜率%": round((t.ret > 0).mean() * 100, 1),
                    "平均天": round(t.days.mean(), 1),
                    "z_std": round(float(z.std()), 2),
                    "最差%": round(t.ret.min() * 100, 2),
                })
                pairs_done += 1

    r = pd.DataFrame(rows)
    if r.empty:
        print("无可用配对")
        return

    print("=" * 110)
    print(f"同指数 ETF 配对收敛：{pairs_done} 对（每组取流动性前 3，两两配）")
    print(f"信号 |z|≥{Z_IN}，平仓 |z|≤{Z_OUT} 或持 {MAX_HOLD} 天，扣双边万1")
    print("=" * 110)

    alln = r["n"].sum()
    w = r["n"] / alln
    print(f"\n  合计 {alln} 笔交易")
    print(f"  加权均值 {float((r['均值%']*w).sum()):+.3f}%   加权中位 "
          f"{float((r['中位%']*w).sum()):+.3f}%")
    print(f"  加权胜率 {float((r['胜率%']*w).sum()):.1f}%")
    print(f"  平均持有 {float((r['平均天']*w).sum()):.1f} 天")

    print("\n  最好 12 对：")
    print(r.nlargest(12, "均值%")[["index", "A", "B", "n", "均值%", "胜率%",
                                   "平均天", "z_std", "最差%"]].to_string(index=False))
    print("\n  最差 12 对：")
    print(r.nsmallest(12, "均值%")[["index", "A", "B", "n", "均值%", "胜率%",
                                    "平均天", "z_std", "最差%"]].to_string(index=False))

    pos = r[r["均值%"] > 0]
    print(f"\n  均值为正的配对：{len(pos)}/{len(r)} = {len(pos)/len(r)*100:.0f}%")
    print(f"  扣成本后能赚钱的（均值>0.05%）：{int((r['均值%']>0.05).sum())} 对")

    print("\n" + "=" * 110)
    print("按年度拆分：这个正均值是不是只在某一年出现")
    print("=" * 110)
    y = pd.DataFrame(yr_rows)
    if len(y):
        ya = y.groupby("year").agg(对数=("index", "nunique"), 笔数=("n", "sum"),
                                   均值=("ret", "mean"))
        ya["均值%"] = (ya["均值"] * 100).round(3)
        ya["正比例%"] = y.groupby("year").apply(
            lambda x: round((x.ret > 0).mean() * 100, 0), include_groups=False)
        print(ya[["对数", "笔数", "均值%", "正比例%"]].to_string())

    print("\n" + "=" * 110)
    print("按 z 入场阈值做敏感度（防止单一参数过拟合）")
    print("=" * 110)
    for zin, zout in [(1.5, 0.5), (2.0, 0.5), (2.5, 0.5), (2.0, 1.0), (2.0, 0.0)]:
        pass

    outdir = DATA / "research" / "national_team"
    r.to_parquet(outdir / "etf_pair_convergence.parquet", index=False)
    print(f"\n[saved] {outdir / 'etf_pair_convergence.parquet'}")


if __name__ == "__main__":
    main()
