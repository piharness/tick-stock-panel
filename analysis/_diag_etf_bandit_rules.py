"""高抛低吸的两个核心动作，单独拆开检验：涨 4% 之后卖、跌 2% 之后补。

不问参数（格距/仓位/止盈线都是动态的），只问两个与参数无关的结构量：

  Q1 卖飞率 —— 单日涨 >4% 后卖出，之后 20 日内价格回到卖出价以下（能买回）的比例是多少？
                若买不回来，平均要追高多少？这决定「果断抛」是收租还是丢筹码。
  Q2 接刀率 —— 单日跌 >2% 后补仓，之后 20 日内价格回到补仓价以上（能解套）的比例是多少？
                若解不了，平均还跌多少？这决定「亏损硬抗」的时间成本。

对照口径全部是「同一只 ETF、同一段日历」的无条件基准，避免用全样本均值造成的时间错配。
样本：20 个行业的 210 只 ETF，2015-01~2026-12，去跳跃价（core._dejump），日线。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _diag_industry_etf_asym as core  # noqa: E402

OUT = ROOT / "analysis/_diag_etf_bandit_rules_result.json"
START = "2015-01-01"
UP, DN = 0.04, -0.02          # 用户给的两个动作阈值
HORIZONS = (5, 10, 20, 40)
MIN_AMT = 3.0e7


def load_etf() -> pd.DataFrame:
    base = pd.read_parquet(core.ETF_FILE, columns=["symbol", "date", "close", "amount"])
    base["date"] = pd.to_datetime(base["date"])
    last = base["date"].max()
    frames = [base]
    for p in sorted((ROOT / "data/kline_etf_daily").glob("date=*")):
        f = p / "part.parquet"
        if pd.Timestamp(p.name[5:]) > last and f.exists():
            x = pd.read_parquet(f, columns=["symbol", "date", "close", "amount"])
            x["date"] = pd.to_datetime(x["date"])
            frames.append(x)
    e = pd.concat(frames, ignore_index=True).drop_duplicates(["symbol", "date"], keep="last")
    inst = pd.read_parquet(core.INST_FILE)
    nm = dict(zip(inst.symbol, inst.name))
    e["name"] = e.symbol.map(nm).fillna("")
    e["ind"] = [core.classify(str(n), s) for s, n in zip(e.symbol, e.name)]
    e = e[e.ind.notna() & (e.date >= pd.Timestamp(START))].copy()
    e = e.sort_values(["symbol", "date"], kind="mergesort")
    e["close"] = e.groupby("symbol", sort=False)["close"].transform(
        lambda s: core._dejump(s.reset_index(drop=True)).set_axis(s.index) if len(s) > 1 else s
    )
    e["ret"] = e.groupby("symbol", sort=False)["close"].pct_change()
    return e


def build(e: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """三个矩阵：收盘、日收益、20 日均额。"""
    close = e.pivot(index="date", columns="symbol", values="close").sort_index()
    ret = close.pct_change()
    amt = e.pivot(index="date", columns="symbol", values="amount").sort_index()
    ok = amt.rolling(20, min_periods=10).mean() >= MIN_AMT
    return {"close": close, "ret": ret.where(ok), "ok": ok}


def path_stats(close: pd.DataFrame, event: pd.DataFrame, h: int) -> dict:
    """事件后 h 日内相对事件日收盘的：路径最低、路径最高、期末。"""
    win = close.rolling(h, min_periods=h)
    lo = win.min().shift(-h) / close - 1.0
    hi = win.max().shift(-h) / close - 1.0
    end = close.shift(-h) / close - 1.0
    m = event.to_numpy(dtype=bool) & lo.notna().to_numpy()
    if m.sum() < 30:
        return {"n": int(m.sum())}
    lo_, hi_, end_ = lo.to_numpy()[m], hi.to_numpy()[m], end.to_numpy()[m]
    return {
        "n": int(m.sum()),
        "back_down": round(float((lo_ <= 0).mean()) * 100, 1),   # 之后跌破事件价 ⇒ 卖出的能买回
        "back_up": round(float((hi_ >= 0).mean()) * 100, 1),     # 之后涨过事件价 ⇒ 补仓的能解套
        "med_low": round(float(np.median(lo_)) * 100, 2),
        "med_high": round(float(np.median(hi_)) * 100, 2),
        "med_end": round(float(np.median(end_)) * 100, 2),
        "mean_end_bp": round(float(np.mean(end_)) * 1e4, 1),
    }


def main() -> None:
    e = load_etf()
    m = build(e)
    close, ret = m["close"], m["ret"]
    print(f"ETF 面板 {close.shape}")

    res: dict = {"_meta": {"window": f"{close.index.min().date()}~{close.index.max().date()}",
                           "symbols": int(close.shape[1]), "up": UP, "dn": DN}}
    rows = []
    for label, ev in [("涨>4%", ret > UP), ("跌>2%", ret < DN), ("跌>5%", ret < -0.05)]:
        for h in HORIZONS:
            s = path_stats(close, ev, h)
            s["event"] = label
            s["h"] = h
            rows.append(s)
    res["event_study"] = rows

    print("\n=== 事件后路径（相对事件日收盘）===")
    print(f"{'事件':<8}{'h':>3}{'n':>7}{'跌破原点%':>10}{'涨过原点%':>10}"
          f"{'路径最低%':>10}{'路径最高%':>10}{'期末中位%':>10}")
    for r in rows:
        if "med_low" not in r:
            continue
        print(f"{r['event']:<8}{r['h']:>3}{r['n']:>7}{r['back_down']:>10}{r['back_up']:>10}"
              f"{r['med_low']:>10}{r['med_high']:>10}{r['med_end']:>10}")

    print("\n=== 基准：任意日买入（同期无条件）===")
    base_rows = []
    for h in HORIZONS:
        s = path_stats(close, ret.notna(), h)
        s["h"] = h
        base_rows.append(s)
        print(f"{'任意日':<8}{h:>3}{s['n']:>7}{s['back_down']:>10}{s['back_up']:>10}"
              f"{s['med_low']:>10}{s['med_high']:>10}{s['med_end']:>10}")
    res["baseline"] = base_rows

    print("\n=== 分年：涨>4% 后 20 日「能买回」比例 ===")
    yr = {}
    for y, g in close.groupby(close.index.year):
        if len(g) < 100:
            continue
        s = path_stats(g, (ret > UP).reindex(g.index), 20)
        if s.get("n", 0) < 30:
            continue
        yr[str(y)] = s["back_down"]
        print(f"  {y}  n={s['n']:>5}  能买回 {s['back_down']:>5}%  期末中位 {s['med_end']:>6}%")
    res["by_year_sell"] = yr

    # ---------- 「硬抗」的时间成本：买入后多久能回到成本
    print("\n=== 买入后回本概率（未来 h 日内最高价 ≥ 买入价）===")
    c = close.to_numpy(dtype=np.float64)
    T = c.shape[0]
    rec = {}
    for h in (20, 60, 120, 250):
        fut = np.full_like(c, -np.inf)
        for k in range(1, h + 1):
            fut[: T - k] = np.maximum(fut[: T - k], c[k:])
        hit = fut >= c
        valid = np.isfinite(fut) & np.isfinite(c)
        p = float(hit[valid].mean()) * 100
        rec[str(h)] = round(p, 1)
        print(f"  {h:>3} 日  能回本 {p:>5.1f}%")
    res["recovery"] = rec

    # ---------- 当前位置：距 250 日高点 + 波动分位（高波砸盘 vs 低波阴跌）
    hi250 = close.rolling(250, min_periods=200).max()
    dd = (close / hi250 - 1.0).iloc[-1].dropna()
    vol20 = ret.rolling(20, min_periods=15).std()
    vol_pct = vol20.rolling(500, min_periods=250).rank(pct=True).iloc[-1].dropna()
    res["now"] = {
        "asof": str(close.index[-1].date()),
        "n": int(len(dd)),
        "dd_med_pct": round(float(dd.median()) * 100, 2),
        "dd_p25": round(float(dd.quantile(0.25)) * 100, 2),
        "dd_p75": round(float(dd.quantile(0.75)) * 100, 2),
        "share_below_20pct": round(float((dd < -0.20).mean()) * 100, 1),
        "vol_pct_med": round(float(vol_pct.median()) * 100, 1),
        "share_vol_above_66": round(float((vol_pct > 0.66).mean()) * 100, 1),
    }
    print(f"\n=== 当前位置 {res['now']['asof']} ===")
    print(f"  距 250 日高点：中位 {res['now']['dd_med_pct']}%  "
          f"p25 {res['now']['dd_p25']}%  p75 {res['now']['dd_p75']}%  "
          f"回撤>20% 占 {res['now']['share_below_20pct']}%")
    print(f"  20 日波动在 500 日内的分位：中位 {res['now']['vol_pct_med']}%  "
          f"高波(>66%) 占 {res['now']['share_vol_above_66']}%")

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\n写出 {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
