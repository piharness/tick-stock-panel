"""证伪检验 0：复现「大跌日 ETF 成交额不放大」读数，并做口径压力测试。

用户读数：宽基 6 只，2025-11-04~2026-12-10，
        跌>1% 日 ETF 成交额 / 20日均量 中位 = 1.05×；涨>1% 日 = 1.15×。

本脚本目的不是复现数字，而是检验这个读数**能否支撑**「ETF 时代托底不可观测」的结论。
检验项：
  A. 多组候选宽基组合，看 1.05/1.15 是否可复现（口径敏感性）
  B. 中位数 vs 均值 vs 上分位（托底是尾部事件，中位数会抹掉它）
  C. 极端日（跌>2%、>3%）是否放大
  D. ETF 成交额占全市场成交额比重（去趋势口径）
  E. 涨跌日差异的显著性（置换检验）
"""
from __future__ import annotations

import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

ETF_GLOB = str(DATA / "kline_etf_daily" / "date=*" / "part.parquet")
IDX_GLOB = str(DATA / "kline_index_daily" / "date=*" / "part.parquet")
STK_GLOB = str(DATA / "kline_daily_enriched" / "date=*" / "part.parquet")

# 候选组合：看哪一组能复现用户的 1.05/1.15
CANDIDATE_SETS = {
    "classic6": ["510300.SH", "510050.SH", "510500.SH", "159915.SZ", "588000.SH", "512100.SH"],
    "classic4": ["510300.SH", "510050.SH", "510500.SH", "159915.SZ"],
    "csi300_only": ["510300.SH"],
    "big6_with_a500": ["510300.SH", "510500.SH", "159915.SZ", "588000.SH", "512100.SH", "563360.SH"],
    "hs300_family": ["510300.SH", "159919.SZ", "510310.SH", "510330.SH"],
}


def load_etf(con, symbols):
    ph = ",".join(f"'{s}'" for s in symbols)
    q = f"""
    select symbol, date, close, amount, volume
    from read_parquet('{ETF_GLOB}')
    where symbol in ({ph})
    order by symbol, date
    """
    return con.execute(q).df()


def load_index(con, symbol="000300.SH"):
    q = f"""
    select date, close, amount from read_parquet('{IDX_GLOB}')
    where symbol = '{symbol}' order by date
    """
    return con.execute(q).df()


def load_market_amount(con):
    q = f"""
    select date, sum(amount) as mkt_amt, count(*) as n
    from read_parquet('{STK_GLOB}')
    where date >= DATE '2025-10-01'
    group by 1 order by 1
    """
    return con.execute(q).df()


def build_daily(etf: pd.DataFrame, idx: pd.DataFrame) -> pd.DataFrame:
    """按日聚合 ETF 成交额，算 20 日均量与量比。"""
    daily = etf.groupby("date", as_index=False).agg(etf_amt=("amount", "sum"))
    daily = daily.sort_values("date").reset_index(drop=True)
    daily["ma20"] = daily["etf_amt"].shift(1).rolling(20, min_periods=15).mean()
    daily["ratio"] = daily["etf_amt"] / daily["ma20"]

    idx = idx.copy()
    idx["idx_ret"] = idx["close"].pct_change()
    daily = daily.merge(idx[["date", "idx_ret"]], on="date", how="left")
    return daily


def bucket_stats(df: pd.DataFrame, label: str) -> pd.DataFrame:
    d = df.dropna(subset=["ratio", "idx_ret"]).copy()
    bins = [
        ("跌>3%", d.idx_ret < -0.03),
        ("跌2~3%", (d.idx_ret >= -0.03) & (d.idx_ret < -0.02)),
        ("跌1~2%", (d.idx_ret >= -0.02) & (d.idx_ret < -0.01)),
        ("跌0~1%", (d.idx_ret >= -0.01) & (d.idx_ret < 0)),
        ("涨0~1%", (d.idx_ret >= 0) & (d.idx_ret < 0.01)),
        ("涨1~2%", (d.idx_ret >= 0.01) & (d.idx_ret < 0.02)),
        ("涨>2%", d.idx_ret >= 0.02),
    ]
    rows = []
    for name, mask in bins:
        s = d.loc[mask, "ratio"]
        if len(s) == 0:
            continue
        rows.append({
            "组": name, "n": len(s),
            "中位": round(s.median(), 3),
            "均值": round(s.mean(), 3),
            "p75": round(s.quantile(0.75), 3),
            "p90": round(s.quantile(0.90), 3),
            "最大": round(s.max(), 3),
        })
    out = pd.DataFrame(rows)
    out.insert(0, "组合", label)
    return out


def perm_test(a: np.ndarray, b: np.ndarray, n_perm: int = 20000, seed: int = 42) -> tuple[float, float]:
    """中位数差的置换检验（双侧）。"""
    rng = np.random.default_rng(seed)
    obs = np.median(a) - np.median(b)
    pool = np.concatenate([a, b])
    na = len(a)
    cnt = 0
    for _ in range(n_perm):
        rng.shuffle(pool)
        diff = np.median(pool[:na]) - np.median(pool[na:])
        if abs(diff) >= abs(obs):
            cnt += 1
    return obs, (cnt + 1) / (n_perm + 1)


def main() -> None:
    con = duckdb.connect(config={"threads": 8})
    idx = load_index(con, "000300.SH")
    mkt = load_market_amount(con)

    print("=" * 78)
    print("指数样本：000300.SH  ", idx.date.min(), "~", idx.date.max(), f"n={len(idx)}")
    print("=" * 78)

    all_stats = []
    for label, syms in CANDIDATE_SETS.items():
        etf = load_etf(con, syms)
        if etf.empty:
            print(f"[skip] {label}: 无数据")
            continue
        have = sorted(etf.symbol.unique())
        daily = build_daily(etf, idx)
        st = bucket_stats(daily, label)
        all_stats.append(st)
        print(f"\n--- {label}  实际命中 {len(have)}/{len(syms)} 只: {have}")
        print(st.to_string(index=False))

    print("\n" + "=" * 78)
    print("A. 口径敏感性：能否复现 1.05 / 1.15")
    print("=" * 78)
    for st in all_stats:
        down = st.loc[st["组"].isin(["跌1~2%", "跌2~3%", "跌>3%"]), "中位"]
        up = st.loc[st["组"].isin(["涨1~2%", "涨>2%"]), "中位"]
        print(f"  {st['组合'].iloc[0]:18s} 跌>1%中位={down.mean():.3f}  涨>1%中位={up.mean():.3f}")

    print("\n" + "=" * 78)
    print("B/C. classic6 的尾部结构 + 极端日")
    print("=" * 78)
    etf = load_etf(con, CANDIDATE_SETS["classic6"])
    daily = build_daily(etf, idx)
    d = daily.dropna(subset=["ratio", "idx_ret"])

    down1 = d.loc[d.idx_ret < -0.01, "ratio"].values
    up1 = d.loc[d.idx_ret > 0.01, "ratio"].values
    obs, p = perm_test(down1, up1)
    print(f"  跌>1% (n={len(down1)}) 中位={np.median(down1):.3f} 均值={down1.mean():.3f} p90={np.quantile(down1,0.9):.3f}")
    print(f"  涨>1% (n={len(up1)}) 中位={np.median(up1):.3f} 均值={up1.mean():.3f} p90={np.quantile(up1,0.9):.3f}")
    print(f"  中位数差={obs:+.3f}  置换检验 p={p:.4f}")

    # 极端下跌日
    ext = d[d.idx_ret < -0.02].sort_values("ratio", ascending=False)
    print(f"\n  跌>2% 的 {len(ext)} 天，按量比排序（前 12）：")
    print(ext[["date", "idx_ret", "etf_amt", "ma20", "ratio"]].head(12).to_string(index=False))

    print("\n" + "=" * 78)
    print("D. 去趋势口径：ETF 成交额 / 全市场成交额")
    print("=" * 78)
    daily2 = daily.merge(mkt[["date", "mkt_amt"]], on="date", how="left")
    daily2["share"] = daily2["etf_amt"] / daily2["mkt_amt"] * 100
    daily2["share_ma20"] = daily2["share"].shift(1).rolling(20, min_periods=15).mean()
    daily2["share_ratio"] = daily2["share"] / daily2["share_ma20"]
    dd = daily2.dropna(subset=["share_ratio", "idx_ret"])
    print(f"  ETF占全市场成交额：均值 {dd.share.mean():.2f}%  "
          f"区间 {dd.share.min():.2f}% ~ {dd.share.max():.2f}%")
    sd = dd.loc[dd.idx_ret < -0.01, "share_ratio"]
    su = dd.loc[dd.idx_ret > 0.01, "share_ratio"]
    print(f"  占比量比  跌>1% 中位={sd.median():.3f} (n={len(sd)})   涨>1% 中位={su.median():.3f} (n={len(su)})")
    obs2, p2 = perm_test(sd.values, su.values)
    print(f"  中位数差={obs2:+.3f}  置换检验 p={p2:.4f}")
    # 趋势
    x = np.arange(len(dd))
    slope = np.polyfit(x, dd.share.values, 1)[0] * 250
    print(f"  ETF成交额占比年化漂移 = {slope:+.3f} pp/年（趋势项，量比口径未去此趋势）")

    print("\n" + "=" * 78)
    print("E. 全样本量比的分位（classic6）")
    print("=" * 78)
    print(daily["ratio"].describe(percentiles=[0.05, 0.25, 0.5, 0.75, 0.95]).to_string())


if __name__ == "__main__":
    main()
