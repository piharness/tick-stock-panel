"""随机 T+1 基线：随便买一只 ETF、次日卖出，到底能不能赚钱？

用途：检验「底仓 T 收割」的 edge 是否真实存在，还是只是波动率的另一种表述。

池的筛选（按用户要求）：
  - 只取股票型行业/主题 ETF（排除债券、货币、商品）
  - 排除波动很小的（20 日振幅中位 < 1.5%）——红利、低波那一类，没生意
  - 排除波动极端的（20 日振幅中位 > 7%）——科创半导体那一类，浮亏吞掉一切

三种口径，全部同一池、同一区间：
  R1  收盘买 → 次日收盘卖        （最标准的 T+1）
  R2  收盘买 → 次日开盘卖        （隔夜跳空独自承担）
  R3  开盘买 → 次日开盘卖        （最接近实盘的 T+1）
  S   收盘买 → 触及 +0.8% 卖，否则第 60 日收盘强制了结   （策略口径）

**公平性关键**：策略口径必须也有期限上限（60 日），否则「无限持有等回本」对比
「只持 1 天」是不可比的——那样策略永远不亏，因为它从不认亏。
"""
from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
ETF = str(DATA / "kline_etf_daily" / "date=*" / "part.parquet")

AMP_LO, AMP_HI = 1.5, 7.0
TARGET = 0.008
MAX_HOLD = 60
BOND = ["债", "短融", "日利", "添益", "国开", "政金", "信用", "货币", "现金"]
BROAD = ["沪深300", "上证50", "中证500", "中证1000", "中证2000", "中证A500", "A500",
         "创业板", "科创50", "科创100", "科创200", "双创", "深证100", "上证180",
         "中证800", "中证100", "中证全指", "上证综指", "深证成指", "国证2000", "科创综指",
         "MSCI", "中证A50", "亚太精选"]


def load_pool() -> pd.DataFrame:
    con = duckdb.connect(config={"threads": 8})
    df = con.execute(f"""
        select e.symbol, i.name, e.date, e.open, e.high, e.low, e.close
        from read_parquet('{ETF}') e
        left join read_parquet('{DATA}/instruments_etf/*.parquet') i on i.symbol = e.symbol
        where e.close > 0 order by e.symbol, e.date
    """).df()
    con.close()
    df["date"] = pd.to_datetime(df["date"])
    return df


def adj_split(g: pd.DataFrame) -> pd.DataFrame:
    g = g.sort_values("date").copy()
    c = g["close"].values
    if len(c) < 2:
        return g
    chg = np.concatenate([[0.0], c[1:] / c[:-1] - 1])
    f = np.ones(len(c))
    for i in np.where(np.abs(chg) > 0.30)[0]:
        f[:i] *= c[i] / c[i - 1]
    for col in ("open", "high", "low", "close"):
        g[col] = g[col].values * f
    return g


def keep(name: str, amp: float) -> tuple[bool, str]:
    if not isinstance(name, str):
        return False, "无名"
    if any(k in name for k in BOND):
        return False, "债券货币"
    if any(k in name for k in BROAD):
        return False, "宽基"
    if amp < AMP_LO:
        return False, f"波动小({amp:.1f}%)"
    if amp > AMP_HI:
        return False, f"波动极端({amp:.1f}%)"
    return True, ""


def simulate(g: pd.DataFrame) -> dict:
    o, h, l, c = g["open"].values, g["high"].values, g["low"].values, g["close"].values
    n = len(g)
    r1, r2, r3, s_ret, s_dd, s_inf = [], [], [], [], [], []
    for i in range(n - 1):
        r1.append(c[i + 1] / c[i] - 1)          # 收盘→次日收盘
        r2.append(o[i + 1] / c[i] - 1)          # 收盘→次日开盘
        r3.append(o[i + 1] / o[i] - 1)          # 开盘→次日开盘
        # 策略：次日及之后触及 +0.8% 则按目标价成交，否则第 60 日收盘了结
        tp = c[i] * (1 + TARGET)
        end = min(i + 1 + MAX_HOLD, n)
        hit = None
        for j in range(i + 1, end):
            if h[j] >= tp:
                hit = j
                break
        if hit is not None:
            s_ret.append(TARGET)
        else:
            s_ret.append(c[end - 1] / c[i] - 1)
        # 无限持有：不设 60 日上限，一直拿到出清或样本结束
        hit_inf = None
        for j in range(i + 1, n):
            if h[j] >= tp:
                hit_inf = j
                break
        s_inf.append(TARGET if hit_inf is not None else c[n - 1] / c[i] - 1)
    # 只在「从 250 日高点回撤 ≥20%」时入场（v2 §5 的筛选条件）
    s_dd = []
    roll_max = pd.Series(c).rolling(250, min_periods=200).max().values
    for i in range(n - 1):
        if np.isnan(roll_max[i]) or c[i] / roll_max[i] - 1 > -0.20:
            continue
        tp = c[i] * (1 + TARGET)
        end = min(i + 1 + MAX_HOLD, n)
        hit = None
        for j in range(i + 1, end):
            if h[j] >= tp:
                hit = j
                break
        s_dd.append(TARGET if hit is not None else c[end - 1] / c[i] - 1)

    return {"r1": r1, "r2": r2, "r3": r3, "s": s_ret, "s_dd": s_dd, "s_inf": s_inf}


def stats(x: list[float], label: str) -> dict:
    a = np.array(x, dtype=float)
    a = a[~np.isnan(a)]
    if len(a) == 0:
        return {}
    return {
        "口径": label, "n": len(a),
        "均值%": round(a.mean() * 100, 3),
        "中位%": round(np.median(a) * 100, 3),
        "std%": round(a.std() * 100, 2),
        "胜率%": round((a > 0).mean() * 100, 1),
        "≥0.8%占比": round((a >= TARGET).mean() * 100, 1),
        "≤−2%占比": round((a <= -0.02).mean() * 100, 1),
        "P5%": round(np.percentile(a, 5) * 100, 2),
        "P95%": round(np.percentile(a, 95) * 100, 2),
        "最差%": round(a.min() * 100, 2),
    }


def main() -> None:
    pd.set_option("display.width", 240)
    raw = load_pool()

    pool = []
    excluded = {}
    for sym, g in raw.groupby("symbol", sort=False):
        g = adj_split(g)
        if len(g) < 200:
            continue
        name = g["name"].iloc[0]
        amp = float((((g.high - g.low) / g.close.shift(1)).dropna()).median() * 100)
        ok, why = keep(name, amp)
        if ok:
            g = g.copy()
            g["amp"] = amp
            pool.append(g)
        else:
            excluded[why] = excluded.get(why, 0) + 1

    print("=" * 100)
    print(f"ETF 池：{len(pool)} 只（振幅 {AMP_LO}%–{AMP_HI}%）")
    print("=" * 100)
    print("  排除：", {k: v for k, v in sorted(excluded.items(), key=lambda x: -x[1])})

    all_r = {"r1": [], "r2": [], "r3": [], "s": [], "s_dd": [], "s_inf": []}
    per_etf = []
    for g in pool:
        sim = simulate(g)
        for k in all_r:
            all_r[k].extend(sim[k])
        per_etf.append({
            "symbol": g["symbol"].iloc[0],
            "name": g["name"].iloc[0],
            "amp": g["amp"].iloc[0],
            "r1_mean": np.mean(sim["r1"]) * 100,
            "s_mean": np.mean(sim["s"]) * 100,
            "s_dd_mean": np.mean(sim["s_dd"]) * 100 if sim["s_dd"] else np.nan,
            "s_dd_n": len(sim["s_dd"]),
        })

    rows = [
        stats(all_r["r1"], "R1 收盘→次日收盘"),
        stats(all_r["r2"], "R2 收盘→次日开盘"),
        stats(all_r["r3"], "R3 开盘→次日开盘"),
        stats(all_r["s"], f"S  策略(0.8%,{MAX_HOLD}日上限)"),
        stats(all_r["s_dd"], "S↓ 策略+跌20%才入场"),
        stats(all_r["s_inf"], "S∞ 策略+无限持有到出清"),
    ]
    print("\n" + "=" * 100)
    print("全池合并分布（每只 ETF 逐日入场，T+1 一次往返）")
    print("=" * 100)
    print(pd.DataFrame(rows).to_string(index=False))

    print("\n" + "=" * 100)
    print("按振幅分组：随机 T+1 的期望与尾部")
    print("=" * 100)
    pe = pd.DataFrame(per_etf)
    pe["组"] = pd.cut(pe["amp"], [AMP_LO, 2.5, 3.5, 5.0, AMP_HI],
                      labels=["1.5-2.5%", "2.5-3.5%", "3.5-5%", "5-7%"])
    grp = pe.groupby("组", observed=True).agg(
        只数=("symbol", "count"),
        随机T1均值=("r1_mean", "mean"),
        策略均值=("s_mean", "mean"),
    ).round(3)
    grp["策略−随机"] = (grp["策略均值"] - grp["随机T1均值"]).round(3)
    print(grp.to_string())

    print("\n" + "=" * 100)
    print("随机 T+1 达不到 0.8% 的那部分，策略靠什么补？（分解）")
    print("=" * 100)
    r1 = np.array(all_r["r1"])
    s = np.array(all_r["s"])
    p_hit = (s == TARGET).mean()
    p_miss = 1 - p_hit
    miss = s[s != TARGET]
    print(f"  策略 60 日内触及 0.8% 的比例：{p_hit*100:.1f}%")
    print(f"  未触及那部分（{p_miss*100:.1f}%）的均值：{miss.mean()*100:+.3f}%  "
          f"中位：{np.median(miss)*100:+.3f}%  最差：{miss.min()*100:.2f}%")
    print(f"  随机 T+1 当日 ≥0.8% 的比例：{(r1 >= TARGET).mean()*100:.1f}%")
    print(f"  ⇒ 策略把命中率从 {(r1>=TARGET).mean()*100:.1f}% 提到 {p_hit*100:.1f}%，"
          f"代价是把 {p_miss*100:.1f}% 的仓位拖到最坏 {miss.min()*100:.2f}%")

    print("\n" + "=" * 100)
    print("每只 ETF 的「策略均值 − 随机均值」，最好与最差各 10 只")
    print("=" * 100)
    pe["diff"] = (pe["s_mean"] - pe["r1_mean"]).round(3)
    print(pe.nlargest(10, "diff")[["symbol", "name", "amp", "r1_mean", "s_mean", "diff"]]
          .to_string(index=False))
    print("...")
    print(pe.nsmallest(10, "diff")[["symbol", "name", "amp", "r1_mean", "s_mean", "diff"]]
          .to_string(index=False))

    print("\n" + "=" * 100)
    print("分年度：策略均值 vs 随机 T+1（判断是不是只是下跌市特例）")
    print("=" * 100)
    yearly = []
    for g in pool:
        g2 = g.reset_index(drop=True)
        c = g2["close"].values
        h = g2["high"].values
        yr = g2["date"].dt.year.values
        for i in range(len(g2) - 1):
            tp = c[i] * (1 + TARGET)
            end = min(i + 1 + MAX_HOLD, len(g2))
            hit = None
            for j in range(i + 1, end):
                if h[j] >= tp:
                    hit = j
                    break
            sv = TARGET if hit is not None else c[end - 1] / c[i] - 1
            yearly.append({"year": yr[i], "r1": c[i + 1] / c[i] - 1, "s": sv})
    ydf = pd.DataFrame(yearly)
    yg = ydf.groupby("year").agg(n=("r1", "size"), 随机=("r1", "mean"), 策略=("s", "mean"))
    yg["随机%"] = (yg["随机"] * 100).round(3)
    yg["策略%"] = (yg["策略"] * 100).round(3)
    yg["差pp"] = (yg["策略%"] - yg["随机%"]).round(3)
    print(yg[["n", "随机%", "策略%", "差pp"]].to_string())

    print("\n" + "=" * 100)
    print("筛选是否有效：全池 vs 指数锚认定的「可做 11 只」")
    print("=" * 100)
    try:
        good = pd.read_parquet(DATA / "research" / "national_team" / "etf_final_list.parquet")
        gd = set(good[good["档"].str.match(r"^[ABC]$")]["symbol"])
        sub = pe[pe["symbol"].isin(gd)]
        print(f"  可做清单 {len(gd)} 只，池内命中 {len(sub)} 只")
        if len(sub):
            print(f"  随机T+1均值 {sub.r1_mean.mean():+.3f}%   策略均值 {sub.s_mean.mean():+.3f}%")
            print(f"  全池随机   {pe.r1_mean.mean():+.3f}%   全池策略   {pe.s_mean.mean():+.3f}%")
            print(sub[["symbol", "name", "amp", "r1_mean", "s_mean", "s_dd_mean", "s_dd_n"]]
                  .sort_values("s_mean", ascending=False).to_string(index=False))
    except Exception as e:
        print("  跳过：", e)

    print("\n" + "=" * 100)
    print("跌20%才入场是否改善期望（全池）")
    print("=" * 100)
    pe2 = pe.dropna(subset=["s_dd_mean"])
    print(f"  有入场样本的 ETF {len(pe2)} 只")
    print(f"  无条件策略均值 {pe.s_mean.mean():+.3f}%  →  跌20%策略均值 {pe2.s_dd_mean.mean():+.3f}%")
    print(f"  改善 {(pe2.s_dd_mean.mean()-pe2.s_mean.mean()):+.3f}pp")

    outdir = DATA / "research" / "national_team"
    pe.to_parquet(outdir / "random_t1_baseline.parquet", index=False)
    print(f"\n[saved] {outdir / 'random_t1_baseline.parquet'}")


if __name__ == "__main__":
    main()
