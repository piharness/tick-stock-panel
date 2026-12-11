"""同指数 ETF 配对：参数敏感度 + 底仓再平衡版（不做空，个人可执行）。

为什么要这个版本：
  上一版是「买 A 卖 B」的双边对冲，需要融券——个人做不了，券源也未必有。
  现实做法是「两只各持底仓，价差偏离时调比例」：
    z > +2（A 相对贵）→ A 减到 30%、B 加到 70%
    z < -2（B 相对贵）→ 反过来
    |z| < 0.5 → 回到 50/50
  这样不需要做空，只承担两只的价差，且始终满仓（不承担空仓择时）。

同时做参数敏感度：如果只在某一个 z 阈值上正，就是过拟合。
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

LOOKBACK = 60
COST = 0.0002
MIN_AMT_YI = 1.0


def load_adj() -> pd.DataFrame:
    con = duckdb.connect(config={"threads": 8})
    df = con.execute(f"""
        select symbol, date, close, amount from read_parquet('{ETF}')
        where close > 0 order by symbol, date
    """).df()
    con.close()
    df["date"] = pd.to_datetime(df["date"])
    out = []
    for sym, g in df.groupby("symbol", sort=False):
        g = g.sort_values("date").copy()
        c = g["close"].values
        if len(c) > 1:
            chg = np.concatenate([[0.0], c[1:] / c[:-1] - 1])
            f = np.ones(len(c))
            for i in np.where(np.abs(chg) > 0.30)[0]:
                f[:i] *= c[i] / c[i - 1]
            g["close"] = c * f
        out.append(g)
    return pd.concat(out, ignore_index=True)


def pair_signal(px, a, b):
    ga = px[px.symbol == a].set_index("date")["close"]
    gb = px[px.symbol == b].set_index("date")["close"]
    both = pd.concat([ga.rename("A"), gb.rename("B")], axis=1).dropna()
    if len(both) < LOOKBACK + 20:
        return None
    ratio = np.log(both["A"] / both["B"])
    mu = ratio.rolling(LOOKBACK, min_periods=LOOKBACK - 10).mean()
    sd = ratio.rolling(LOOKBACK, min_periods=LOOKBACK - 10).std()
    z = ((ratio - mu) / sd).dropna()
    if len(z) < 40:
        return None
    return both.reindex(z.index), z


def hedge_version(both, z, zin, zout, maxhold):
    """双边对冲：z>0 卖 A 买 B。"""
    trades, pos = [], None
    r = np.log(both["A"] / both["B"])
    for k in range(len(z) - 1):
        zi = z.iloc[k]
        if pos is None and abs(zi) >= zin:
            pos = {"k": k, "sign": -np.sign(zi), "r0": r.iloc[k]}
        elif pos is not None:
            held = k - pos["k"]
            if abs(zi) <= zout or held >= maxhold:
                trades.append({"ret": pos["sign"] * (r.iloc[k] - pos["r0"]) - COST,
                               "days": held, "date": z.index[k]})
                pos = None
    return pd.DataFrame(trades)


def rebalance_version(both, z, zin, zout):
    """底仓再平衡：不做空，两侧各 50% 起，偏离时调比例。"""
    retA = both["A"].pct_change().fillna(0).values
    retB = both["B"].pct_change().fillna(0).values
    wA, wB = 0.5, 0.5
    nav, weights = [], []
    for k in range(len(z)):
        zi = z.iloc[k]
        # 先按昨日权重吃当日收益
        nav.append(wA * retA[k] + wB * retB[k])
        # 再按信号调仓（次日生效，这里用当日收盘信号）
        if zi >= zin and abs(wA - 0.3) > 1e-9:
            turn = abs(wA - 0.3)
            nav[-1] -= turn * COST
            wA, wB = 0.3, 0.7
        elif zi <= -zin and abs(wB - 0.3) > 1e-9:
            turn = abs(wB - 0.3)
            nav[-1] -= turn * COST
            wA, wB = 0.7, 0.3
        elif abs(zi) <= zout and abs(wA - 0.5) > 1e-9:
            turn = abs(wA - 0.5)
            nav[-1] -= turn * COST
            wA, wB = 0.5, 0.5
        weights.append(wA)
    nv = (1 + pd.Series(nav)).cumprod()
    return nv, weights


def main() -> None:
    pd.set_option("display.width", 240)
    px = load_adj()
    amt = px.groupby("symbol")["amount"].mean()
    liq = set(amt[amt >= MIN_AMT_YI * 1e8].index)
    m = pd.read_parquet(MAP)
    m = m[(m["corr"] >= 0.95) & (m["etf"].isin(liq))]
    cand = m.merge(amt.rename("amt"), left_on="etf", right_index=True).sort_values(
        "amt", ascending=False)

    pairs = []
    for idx, grp in cand.groupby("index"):
        syms = grp["etf"].tolist()[:3]
        for i in range(len(syms)):
            for j in range(i + 1, len(syms)):
                s = pair_signal(px, syms[i], syms[j])
                if s is not None:
                    pairs.append((idx, syms[i], syms[j], s))

    print("=" * 110)
    print("参数敏感度：不同 z 入场阈值下的对冲版")
    print("=" * 110)
    print(f"  可用配对 {len(pairs)}")
    for zin, zout in [(1.5, 0.5), (2.0, 0.5), (2.5, 0.5), (2.0, 0.0), (2.0, 1.0)]:
        allt = []
        for _, a, b, (both, z) in pairs:
            t = hedge_version(both, z, zin, zout, 30)
            if len(t):
                allt.append(t)
        if not allt:
            continue
        T = pd.concat(allt)
        print(f"  z_in={zin} z_out={zout}: n={len(T):4d}  均值={T.ret.mean()*100:+.3f}%  "
              f"中位={T.ret.median()*100:+.3f}%  胜率={(T.ret>0).mean()*100:.1f}%  "
              f"平均天={T.days.mean():.1f}  最差={T.ret.min()*100:.1f}%")

    print("\n" + "=" * 110)
    print("底仓再平衡版（不做空，各 50% 起，z≥2 调 30/70，|z|≤0.5 回 50/50）")
    print("=" * 110)
    rows = []
    for idx, a, b, (both, z) in pairs:
        nv, w = rebalance_version(both, z, 2.0, 0.5)
        if len(nv) < 40:
            continue
        days = len(nv)
        total = nv.iloc[-1] - 1
        # 同期等权买入持有（基准）：两只各 50% 不动
        retA = both["A"].pct_change().fillna(0)
        retB = both["B"].pct_change().fillna(0)
        bh = ((1 + 0.5 * retA + 0.5 * retB).prod() - 1)
        rows.append({"index": idx, "A": a, "B": b, "days": days,
                     "策略%": round(total * 100, 2),
                     "基准%": round(bh * 100, 2),
                     "超额pp": round((total - bh) * 100, 2),
                     "调仓天数": int((np.diff(w) != 0).sum()),
                     "年化超额%": round(((1+total)/(1+bh)) ** (250/days) * 100 - 100, 1)})
    R = pd.DataFrame(rows)
    if len(R):
        print(f"  配对 {len(R)} 个")
        print(f"  策略平均 {R['策略%'].mean():+.2f}%  基准平均 {R['基准%'].mean():+.2f}%  "
              f"平均超额 {R['超额pp'].mean():+.2f}pp")
        print(f"  超额为正的配对：{int((R['超额pp']>0).sum())}/{len(R)}")
        print("\n  超额最好的 12 对：")
        print(R.nlargest(12, "超额pp").to_string(index=False))
        print("\n  超额最差的 8 对：")
        print(R.nsmallest(8, "超额pp").to_string(index=False))
        R.to_parquet(DATA / "research" / "national_team" / "etf_pair_rebalance.parquet",
                     index=False)


if __name__ == "__main__":
    main()
