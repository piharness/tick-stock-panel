"""用 599 个指数的 5 年日线算回归锚，并把每只 ETF 匹配到它真正跟踪的指数。

两件事：
  A. 指数锚：对每个指数，找「从 250 日高点回撤 ≥20%」的入场日，
     统计之后 120 个交易日的绝对收益与相对基准的超额收益。
  B. ETF→指数匹配：用 13 个月重叠区间的日收益相关性，取最高者。
     这比按名称猜跟踪指数可靠——名称会骗人（「人工智能ETF」可能跟踪的是算力指数）。

基准：优先 000985 中证全指；缺失则用全部指数当日收益的中位数。

判据（与 v3 §2 第 6 条一致）：
  有锚 = 120 日超额 > 0 且 跑赢率 ≥ 60%。
  同时给出绝对口径（120 日正收益概率），因为单标的 T 策略只持有这一只，绝对比相对更相关。
"""
from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
IDX5Y = str(DATA / "index_daily_5y" / "symbol=*" / "part.parquet")
ETF = str(DATA / "kline_etf_daily" / "date=*" / "part.parquet")

DRAWDOWN = 0.20
HORIZON = 120
MIN_ENTRIES = 4


def load_index_5y() -> pd.DataFrame:
    con = duckdb.connect(config={"threads": 8})
    df = con.execute(f"""
        select symbol, name, date, close from read_parquet('{IDX5Y}')
        order by symbol, date
    """).df()
    con.close()
    df["date"] = pd.to_datetime(df["date"])
    return df


def build_benchmark(df: pd.DataFrame) -> pd.Series:
    """基准：中证全指优先，否则用横截面中位收益累乘。"""
    pivot = df.pivot_table(index="date", columns="symbol", values="close")
    # 000985 中证全指在新浪取不到（返回 0 行），退到沪深300 作市场基准
    for cand in ("000985.SH", "000300.SH", "000905.SH"):
        if cand in pivot.columns and pivot[cand].notna().sum() > 500:
            return pivot[cand].dropna().rename("bench")   # 必须是价格，调用方按价格算区间收益
    # fallback 也是价格序列：把横截面中位收益累乘回净值
    med = pivot.pct_change().median(axis=1).fillna(0)
    return (1 + med).cumprod().rename("bench")


def index_anchor(df: pd.DataFrame, bench: pd.Series) -> pd.DataFrame:
    rows = []
    for sym, sub in df.groupby("symbol"):
        sub = sub.sort_values("date")
        s = sub.set_index("date")["close"]
        if len(s) < 500:
            continue
        roll_max = s.rolling(250, min_periods=200).max()
        dd = s / roll_max - 1

        # 回撤穿越 -20%，60 日内去重
        last = None
        entries = []
        for dt, flag in (dd <= -DRAWDOWN).items():
            if flag and (last is None or (dt - last).days > 60):
                entries.append(dt)
                last = dt
        if len(entries) < MIN_ENTRIES:
            continue

        abs_r, ex_r = [], []
        idx = s.index
        b = bench.reindex(idx).ffill()
        for dt in entries:
            pos = idx.get_loc(dt)
            if pos + HORIZON >= len(s):
                continue
            abs_r.append(s.iloc[pos + HORIZON] / s.iloc[pos] - 1)
            ex_r.append(abs_r[-1] - (b.iloc[pos + HORIZON] / b.iloc[pos] - 1))
        if len(abs_r) < MIN_ENTRIES:
            continue

        a = np.array(abs_r)
        e = np.array(ex_r)
        rows.append({
            "symbol": sym,
            "name": sub["name"].iloc[0],
            "入场次数": len(a),
            "120日均值%": round(a.mean() * 100, 1),
            "120日正收益%": round((a > 0).mean() * 100, 0),
            "120日超额%": round(e.mean() * 100, 1),
            "120日跑赢%": round((e > 0).mean() * 100, 0),
            "120日P10%": round(np.percentile(a, 10) * 100, 1),
        })
    out = pd.DataFrame(rows)
    out["有锚"] = (out["120日超额%"] > 0) & (out["120日跑赢%"] >= 60)
    return out.sort_values("120日超额%", ascending=False)


def match_etf_to_index(anchor: pd.DataFrame) -> pd.DataFrame:
    """把候选主题 ETF 匹配到它真正跟踪的指数（日收益相关性最高者）。

    只匹配 etf_anchor_list.parquet 里 cls=='theme' 且有 200 天以上数据的 ETF，
    避免全量 1747 只里的空数据与低相关噪声。
    """
    con = duckdb.connect(config={"threads": 8})
    etf = con.execute(f"""
        select symbol, date, close from read_parquet('{ETF}')
        where close > 0 order by symbol, date
    """).df()
    con.close()
    etf["date"] = pd.to_datetime(etf["date"])

    # 份额拆分复权（与 _diag_etf_anchor_list.py 同口径）：
    # ETF 有 10% 涨跌停，单日 |涨跌| > 15% 只可能是拆分。
    # 不修这一步，拆分日的 −50% 会把相关性从 0.99 压到 0.48。
    parts = []
    for sym, g in etf.groupby("symbol", sort=False):
        g = g.sort_values("date").copy()
        c = g["close"].values
        if len(c) < 2:
            parts.append(g)
            continue
        chg = np.concatenate([[0.0], c[1:] / c[:-1] - 1])
        f = np.ones(len(c))
        for i in np.where(np.abs(chg) > 0.15)[0]:
            f[:i] *= c[i] / c[i - 1]
        g["close"] = c * f
        parts.append(g)
    etf = pd.concat(parts, ignore_index=True)
    etf["ret"] = etf.groupby("symbol")["close"].pct_change()

    cand = pd.read_parquet(DATA / "research" / "national_team" / "etf_anchor_list.parquet")
    cand = cand[cand["cls"] == "theme"]["symbol"].tolist()
    keep = [e for e in cand if e in set(etf.symbol.unique())]
    etf = etf[etf.symbol.isin(keep)]

    ep = etf.pivot_table(index="date", columns="symbol", values="ret")

    idx = load_index_5y()
    idx["ret"] = idx.groupby("symbol")["close"].pct_change()
    ip = idx.pivot_table(index="date", columns="symbol", values="ret")

    common = ep.index.intersection(ip.index)
    ep, ip = ep.loc[common], ip.loc[common]
    # 至少 100 个有效收益日
    ep = ep.loc[:, ep.notna().sum() >= 100]
    ip = ip.loc[:, ip.notna().sum() >= 100]
    print(f"  ETF {ep.shape[1]} 只 × 指数 {ip.shape[1]} 个，重叠 {len(common)} 个交易日")

    rows = []
    for etf_sym in ep.columns:
        a = ep[etf_sym]
        ok = a.notna()
        if ok.sum() < 100:
            continue
        # 按列成对删 NaN。旧写法 b.notna().all(axis=1) 要求 576 个指数同一天全有数据，
        # 会剔掉大量日期，把科创芯片与科创芯片指数的相关性压到 0.48（明显错误）。
        b = ip.reindex(a.index)
        corr = b.corrwith(a, drop=True)
        corr = corr.dropna()
        if corr.empty:
            continue
        top = corr.nlargest(2)
        rows.append({
            "etf": etf_sym,
            "index": top.index[0],
            "corr": round(float(top.iloc[0]), 3),
            "index2": top.index[1] if len(top) > 1 else None,
            "corr2": round(float(top.iloc[1]), 3) if len(top) > 1 else np.nan,
        })
    m = pd.DataFrame(rows)

    # 挂上锚
    a1 = anchor.set_index("symbol")
    for col in ["name", "120日超额%", "120日跑赢%", "120日均值%", "120日正收益%", "有锚", "入场次数"]:
        m[f"idx_{col}"] = m["index"].map(a1[col])
    m["idx_name"] = m["idx_name"].fillna(m["index"])
    return m


def main() -> None:
    pd.set_option("display.width", 240)
    df = load_index_5y()
    if df.empty:
        print("指数 5 年数据为空，先跑 analysis/_fetch_index_5y.py")
        return
    print(f"指数 {df.symbol.nunique()} 个，{df.date.min().date()} ~ {df.date.max().date()}，"
          f"{df.date.nunique()} 个交易日")

    bench = build_benchmark(df)
    bname = "000985.SH 中证全指" if df[df.symbol == "000985.SH"].shape[0] > 500 else "000300.SH 沪深300"
    print(f"基准：{bname}")

    anchor = index_anchor(df, bench)
    outdir = DATA / "research" / "national_team"
    outdir.mkdir(parents=True, exist_ok=True)
    anchor.to_parquet(outdir / "index_anchor_5y.parquet", index=False)

    print("=" * 110)
    print("指数回归锚 Top 30（跌 20% 后 120 日）")
    print("=" * 110)
    print(anchor.head(30).to_string(index=False))
    print(f"\n  有锚 {int(anchor['有锚'].sum())} / {len(anchor)}")
    print("\n  有锚指数：")
    print("  " + "、".join(anchor.loc[anchor["有锚"], "name"].head(40).tolist()))

    print("\n" + "=" * 110)
    print("最差 15（跌 20% 后继续跌，不能建底仓）")
    print("=" * 110)
    print(anchor.tail(15).to_string(index=False))

    print("\n" + "=" * 110)
    print("ETF → 指数 匹配（日收益相关性）")
    print("=" * 110)
    m = match_etf_to_index(anchor)
    m.to_parquet(outdir / "etf_index_map.parquet", index=False)

    print(m[["etf", "corr", "index", "idx_name", "idx_120日超额%",
             "idx_120日跑赢%", "idx_有锚"]].sort_values("corr", ascending=False)
          .head(45).to_string(index=False))
    print(f"\n  匹配 {len(m)} 只；相关中位 {m['corr'].median():.3f}，"
          f">0.95 的 {int((m['corr']>0.95).sum())} 只，<0.8 的 {int((m['corr']<0.8).sum())} 只")
    print(f"  映射到的指数里有锚 {int((m['idx_有锚']==True).sum())} 只")


if __name__ == "__main__":
    main()
