"""给 159792 找历史类比：全样本池里，有没有哪只/哪一段走势和它现在最像，后面怎么走的。

三个必须交代清楚的口径问题：

1. **只用过去匹配，不用未来**。相似度只看窗口内的累计收益路径（起点归零），
   前瞻收益完全留作结果，不参与排序。
2. **配对去重**。同一只票的相邻窗口高度重叠（120 日窗口逐日滑动 = 相关性 0.99 的重复样本），
   所以每只票每个非重叠块只留一条，否则"最相似的 8 条"会是同一段行情的 8 个平移。
3. **对照组**。形态相似本身可能什么都不是，真正的信息可能只是"回撤到多深"。
   所以同时给两个对照：
     状态对照 R：同样回撤深度（±15pp）、但形态随机（从满足条件的窗口里随机抽）
     全样本 A：不做任何条件
   只有当 M（形态匹配）显著优于 R（状态匹配）时，"走势像"才算是信息。

样本：data/.scratch/etf_band/raw 下全部有长历史的 ETF（含跨境互联网同类 7 只）。
"""
from __future__ import annotations

import glob
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / ".scratch" / "etf_band" / "raw"
QUERY = "159792.SZ"
WINS = (120, 250)
DD_TOL = 0.15
FWD = (20, 60, 120)


def load_pool() -> dict[str, pd.DataFrame]:
    names = pd.read_parquet(ROOT / "data" / "instruments_etf" / "instruments_etf.parquet")
    nm = dict(zip(names.symbol, names.name))
    out = {}
    for f in sorted(glob.glob(str(RAW / "*.parquet"))):
        sym = Path(f).stem
        d = pd.read_parquet(f).sort_values("date").drop_duplicates("date")
        d = d[d.close > 0].reset_index(drop=True)
        if len(d) < 300:
            continue
        d.attrs["name"] = nm.get(sym, "")
        out[sym] = d
    return out


def prep(d: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    p = d.close.to_numpy(float)
    r = np.diff(np.log(p))
    r[np.abs(r) > 0.15] = 0.0
    dd = p / pd.Series(p).rolling(250, min_periods=60).max().to_numpy() - 1.0
    return p, r, dd


def main() -> None:
    pool = load_pool()
    q = pool[QUERY]
    names = {k: v.attrs.get("name", "") for k, v in pool.items()}
    # 前瞻收益：按票各自算，避免用 0 填补上市前的空档（会把中位数拉向 0）
    nb = {}
    for sym, d in pool.items():
        pp = d.close.to_numpy(float)
        lr = np.r_[np.nan, np.diff(np.log(pp))]
        lr[np.abs(lr) > 0.15] = 0.0
        cs = np.nancumsum(np.nan_to_num(lr))
        idx = d.date.to_numpy()
        per = {}
        for k in FWD:
            v = np.full(len(pp), np.nan)
            v[: len(pp) - k] = cs[k:] - cs[: len(pp) - k]
            per[k] = pd.Series(v, index=idx)
        nb[sym] = per
    peer = {k: pd.concat([nb[s][k] for s in nb], axis=1).mean(axis=1) for k in FWD}
    a60 = np.nanmedian(np.concatenate([nb[s][60].to_numpy() for s in nb]))

    for W in WINS:
        p_q, r_q, dd_q = prep(q)
        xq = np.cumsum(r_q[-W:])
        xq -= xq[0]
        dd_now = float(dd_q[-1])
        q_start = q.date.iloc[-W]
        print(f"\n{'='*78}\n查询窗口 W={W}：{q_start} → {q.date.iloc[-1]}，"
              f"区间累计 {xq[-1]*100:+.1f}%，当前回撤 {dd_now*100:.1f}%（距 250 日高点）")

        cands = []
        for sym, d in pool.items():
            p, r, dd = prep(d)
            if len(r) < W + max(FWD):
                continue
            wv = sliding_window_view(r, W)
            x = np.cumsum(wv, axis=1)
            x -= x[:, :1]
            xq_ = xq
            num = x @ xq_
            den = np.sqrt((x ** 2).sum(1) * (xq_ ** 2).sum())
            corr = np.divide(num, den, out=np.zeros_like(num), where=den > 0)
            rmse = np.sqrt(((x - xq_) ** 2).mean(1))
            end_idx = np.arange(W - 1, len(r))            # 窗口末端在 p 的索引
            dd_end = dd[end_idx]
            ok = np.isfinite(dd_end) & (np.abs(dd_end - dd_now) <= DD_TOL)
            if sym == QUERY:
                ok &= d.date.iloc[end_idx].to_numpy() < q_start   # 自身：不与自己重叠
            # 必须有完整前瞻，否则「最像」全是今天同涨同跌的同类，看了等于没看
            last_ok = len(d) - 1 - max(FWD)
            ok &= end_idx <= last_ok
            for i in np.flatnonzero(ok):
                cands.append(dict(symbol=sym, end=str(d.date.iloc[end_idx[i]])[:10],
                                  corr=float(corr[i]), rmse=float(rmse[i]),
                                  dd=float(dd_end[i]), sig=float(np.std(x[i]))))
        c = pd.DataFrame(cands)
        if c.empty:
            print("  无候选")
            continue
        ca = pd.DataFrame(cands)
        ca["_dt"] = pd.to_datetime(ca.end)
        ca["name"] = ca.symbol.map(names)
        for k in FWD:
            ca[f"f{k}"] = [nb[sym][k].get(dt, np.nan) for sym, dt in zip(ca.symbol, ca.end)]
            ca[f"e{k}"] = ca[f"f{k}"] - [peer[k].get(dt, np.nan) for dt in ca.end]
        ca = ca.dropna(subset=["f60"])

        # 非重叠去重（同一段行情的平移窗口只留一条）
        keep = []
        for sym, g in ca.sort_values("corr", ascending=False).groupby("symbol"):
            last = None
            for i, row in g.iterrows():
                if last is None or (last - row._dt).days >= W * 1.4:
                    keep.append(i)
                    last = row._dt
        c = ca.loc[keep].sort_values("corr", ascending=False).reset_index(drop=True)

        top = c.head(8)
        print("\n  —— 最相似的 8 段（形态相关，已去重、均有 120 日前瞻）——")
        print(top.assign(
            回撤=lambda x: (x.dd * 100).round(1),
            相关=lambda x: x["corr"].round(3),
            f20=lambda x: (x.f20 * 100).round(1),
            f60=lambda x: (x.f60 * 100).round(1),
            e60=lambda x: (x.e60 * 100).round(1),
            f120=lambda x: (x.f120 * 100).round(1),
        )[["symbol", "name", "end", "回撤", "相关", "f20", "f60", "e60", "f120"]]
              .to_string(index=False))

        ctrl = ca.sample(min(600, len(ca)), random_state=7)
        print("\n  —— 对照：60 日收益（%）——")
        print(f"    M 形态最像(去重 {len(c)} 条) : 中位 {c.f60.median()*100:+5.1f}  胜率 {(c.f60>0).mean():.2f}  超额 {c.e60.median()*100:+5.1f}")
        print(f"    R 同回撤随机({len(ctrl)} 条)     : 中位 {ctrl.f60.median()*100:+5.1f}  胜率 {(ctrl.f60>0).mean():.2f}  超额 {ctrl.e60.median()*100:+5.1f}")
        print(f"    A 全样本({len(ca)} 条外的所有日×票): 中位 {a60*100:+5.1f}")

        # 这 100 多条匹配其实是几次事件：按季度聚簇，看 N_eff 有多大
        c["ep"] = c._dt.dt.to_period("Q").astype(str)
        ep = c.groupby("ep").agg(n=("corr", "size"), corr=("corr", "max"),
                                 f60=("f60", "median"), f120=("f120", "median"),
                                 who=("symbol", lambda s: ",".join(sorted(set(s))[:3])))
        print(f"\n  —— 匹配实际是 {len(ep)} 个事件簇（N_eff 远小于条数）——")
        print(ep.assign(f60=lambda x: (x.f60 * 100).round(1),
                        f120=lambda x: (x.f120 * 100).round(1),
                        corr=lambda x: x["corr"].round(3)).to_string())

        ca["q"] = pd.qcut(ca["corr"], 5, labels=["Q1 最不像", "Q2", "Q3", "Q4", "Q5 最像"],
                          duplicates="drop")
        print("\n  —— 按相似度分组的前瞻（「越像越有参考」是否成立）——")
        print(ca.groupby("q", observed=True).agg(
            n=("corr", "size"), corr=("corr", "median"),
            f20=("f20", "median"), f60=("f60", "median"), e60=("e60", "median"),
            up=("f60", lambda s: float((s > 0).mean()))).assign(
            f20=lambda x: x.f20 * 100, f60=lambda x: x.f60 * 100,
            e60=lambda x: x.e60 * 100).round(2).to_string())


if __name__ == "__main__":
    main()
