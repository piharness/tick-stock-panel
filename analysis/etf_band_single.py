"""单只 ETF 的「区间磁吸」体检：把 `etf_band_magnet.py` + `etf_ma20_magnet.py` 的口径搬到一只票上。

用法：
    python analysis/etf_band_single.py 159792
    python analysis/etf_band_single.py 512800 --no-fetch

单只样本没有"品种间独立性"，所以这里只报**效应量 + 自身零模型的百分位**，不报 t。
零模型仍然是"同一只 ETF 的收益、换一种顺序"：
    iid   完全打乱          （毁掉一切序列结构，最激进）
    b20   块长 20 日        （保住月内波动聚集，最保守）
观测落在零模型分布的哪个百分位，就是这一只票的读数。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / ".scratch" / "etf_band" / "raw"
NPATH, W = 400, 20
GRIDS = (0.01, 0.05, 0.10)


def tq(sym: str) -> str:
    c, m = sym.split(".")
    return ("sh" if m == "SH" else "sz" if m == "SZ" else "bj") + c


def fetch(sym: str) -> pd.DataFrame:
    import httpx

    sess = httpx.Client(timeout=20, headers={"User-Agent": "Mozilla/5.0",
                                             "Referer": "https://gu.qq.com/"})
    wins = [("2012-01-01", "2013-12-31"), ("2014-01-01", "2015-12-31"),
            ("2016-01-01", "2017-12-31"), ("2018-01-01", "2019-12-31"),
            ("2020-01-01", "2021-12-31"), ("2022-01-01", "2023-12-31"),
            ("2024-01-01", "2025-12-31"), ("2026-01-01", "2026-12-08")]
    frames = []
    for a, b in wins:
        url = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
               f"?param={tq(sym)},day,{a},{b},640,")
        arr = sess.get(url).json().get("data", {}).get(tq(sym), {}).get("day") or []
        if arr:
            frames.append(pd.DataFrame(
                [(x[0], float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5]))
                 for x in arr],
                columns=["date", "open", "close", "high", "low", "volume"]))
    if not frames:
        raise SystemExit(f"{sym} 取不到数据")
    d = pd.concat(frames).drop_duplicates("date").sort_values("date").reset_index(drop=True)
    d["symbol"] = sym
    RAW.mkdir(parents=True, exist_ok=True)
    d.to_parquet(RAW / f"{sym}.parquet", index=False)
    return d


def runs(c: np.ndarray) -> tuple[int, np.ndarray]:
    ch = np.flatnonzero(c[1:] != c[:-1])
    b = np.r_[-1, ch, len(c) - 1]
    l = np.diff(b) - 1
    return len(ch), (l[1:-1] if len(l) > 2 else np.array([], dtype=int))


def boot(r: np.ndarray, p0: float, rng, block: int) -> np.ndarray:
    T = len(r)
    nb = int(np.ceil(T / block))
    st = rng.integers(0, T, size=(NPATH, nb))
    ii = (st[:, :, None] + np.arange(block)[None, None, :]) % T
    ii = ii.reshape(NPATH, -1)[:, :T]
    return p0 * np.exp(np.cumsum(r[ii], axis=1))


def pct(obs: float, null: np.ndarray, less_is_more: bool = False) -> float:
    """观测在零模型分布里的百分位（>95 / <5 才算异常）。"""
    return float((null < obs).mean() * 100) if not less_is_more else float((null > obs).mean() * 100)


def main() -> None:
    sym = sys.argv[1].upper()
    if "." not in sym:
        sym = ("%s.SH" if sym[0] == "5" else "%s.SZ") % sym
    f = RAW / f"{sym}.parquet"
    if "--no-fetch" not in sys.argv or not f.exists():
        d = fetch(sym)
    else:
        d = pd.read_parquet(f)
    p = d.close.to_numpy(float)
    logr = np.diff(np.log(p))
    logr[np.abs(logr) > 0.15] = 0.0
    rng = np.random.default_rng(20261208)
    sig = float(np.std(logr))

    print(f"=== {sym}  {d.date.iloc[0]} → {d.date.iloc[-1]}  {len(d)} 个交易日 ===")
    print(f"价格 {p[0]:.3f} → {p[-1]:.3f}（{(p[-1]/p[0]-1)*100:+.1f}%）；"
          f"区间 {p.min():.3f}–{p.max():.3f}；日波动 σ={sig*100:.2f}%")
    stale = float(np.mean(np.abs(logr) < 0.001))
    print(f"|日收益| < 0.1% 的「残价日」占 {stale:.1%}（港股通/QDII 休市日常见，零模型同样带它）")
    print(f"一分钱 = {0.01/np.median(p)*100:.2f}% 的中位宽度\n")

    # ---------- T1 格子停留 ----------
    print("=== T1 固定数字格子：停留与换格 vs 自身零模型 ===")
    for g in GRIDS:
        c = np.floor(p / g)
        n_obs, lens = runs(c)
        obs_rate = n_obs / (len(p) - 1)
        for blk in (1, 20):
            paths = boot(logr, p[0], rng, blk)
            cc = np.floor(paths / g)
            nr = (cc[:, 1:] != cc[:, :-1]).sum(axis=1) / (paths.shape[1] - 1)
            pr = pct(obs_rate, nr, less_is_more=True)
            print(f"  格 {g:.2f} 宽 {g/np.median(p)/sig:4.1f}σ  换格 {obs_rate:.4f}/日  "
                  f"零模型[{'iid' if blk==1 else 'b20'}] {np.median(nr):.4f}  "
                  f"观测更粘的百分位 {pr:3.0f}%  "
                  f"停留 中位 {np.median(lens) if lens.size else 0:.0f} / p90 "
                  f"{np.percentile(lens,90) if lens.size else 0:.0f} / 最长 {lens.max() if lens.size else 0}")
        if g == 0.05:
            # 回轨
            ch = np.flatnonzero(c[1:] != c[:-1])
            hit = [bool((c[t + 1:t + 11] == c[t]).any()) for t in ch]
            print(f"        离开 0.05 格后 10 日内回原格：{np.mean(hit):.3f}（{len(hit)} 次离格）")

    # ---------- MA20 ----------
    print("\n=== T2 20 日线：穿越频率 / 贴线占位 / 拉回力 ===")
    ma = pd.Series(p).rolling(W).mean().to_numpy()
    gap = (np.log(ma) - np.log(p))[W:]
    ok = np.isfinite(gap)
    gap = gap[ok]
    s = (gap > 0).astype(np.int8)
    obs_x = float((np.diff(s) != 0).mean())
    for blk in (1, 20):
        paths = boot(logr, p[0], rng, blk)
        m2 = pd.DataFrame(paths.T).rolling(W).mean().to_numpy().T
        gg = (np.log(m2) - np.log(paths))[:, W:][:, :len(s)]
        nx = (np.diff((gg > 0).astype(np.int8), axis=1) != 0).mean(axis=1)
        occ = (np.abs(gg) <= 0.02).mean(axis=1)
        print(f"  穿越/日 {obs_x:.4f} vs 零模型[{'iid' if blk==1 else 'b20'}] {np.median(nx):.4f}"
              f"（观测更少穿越的百分位 {pct(obs_x, nx, True):3.0f}%）"
              f"   |gap|≤2% 占位 {float((np.abs(gap)<=0.02).mean()):.3f} vs {np.median(occ):.3f}"
              f"（百分位 {pct(float((np.abs(gap)<=0.02).mean()), occ):3.0f}%）")
    # β：r_{t+1} ~ gap_t
    f1 = logr[W:]
    n = min(len(gap), len(f1))
    b = float(np.polyfit(gap[:n], f1[:n], 1)[0])
    print(f"  次日收益 ~ gap 的 β = {b:+.4f}（5% 偏离 → {b*0.05*1e4:+.0f}bp/次日）")

    # ---------- M3 区间持留 ----------
    print("\n=== T3 前 20 日高低点当区间，后 20 日是否全程留在里面 ===")
    wv = sliding_window_view(p, W)
    lo, hi = wv.min(axis=1), wv.max(axis=1)
    obs, widths = [], []
    for t in range(2 * W - 1, len(p) - W):
        a, b_ = lo[t - W + 1], hi[t - W + 1]
        fut = p[t + 1:t + 1 + W]
        obs.append(bool((fut <= b_).all() and (fut >= a).all()))
        widths.append((b_ - a) / p[t])
    print(f"  观测持留率 {np.mean(obs):.3f}（{len(obs)} 个锚点，区间中位宽 {np.median(widths)*100:.1f}%）")
    for blk in (1, 5, 20):
        vals = []
        for t in range(2 * W - 1, len(p) - W):
            a, b_ = lo[t - W + 1], hi[t - W + 1]
            T = len(logr)
            st = rng.integers(0, T, size=(NPATH // 4, int(np.ceil(W / blk))))
            ii = (st[:, :, None] + np.arange(blk)[None, None, :]) % T
            ii = ii.reshape(NPATH // 4, -1)[:, :W]
            path = p[t] * np.exp(np.cumsum(logr[ii], axis=1))
            vals.append(float(((path <= b_).all(1) & (path >= a).all(1)).mean()))
        print(f"  零模型[块长 {blk}] {np.mean(vals):.3f}  差 {(np.mean(obs)-np.mean(vals))*100:+.2f}pp")

    # ---------- 方差比 & 最长区间 ----------
    print("\n=== T4 方差比（<1 = 回复，=1 = 随机游走）与最长区间 ===")
    for q in (5, 20, 60):
        cs = np.r_[0.0, np.cumsum(logr)]
        rq = cs[q:] - cs[:-q]
        vr = float(rq.var(ddof=1) / (q * logr.var(ddof=1)))
        nulls = []
        for blk in (1, 20):
            paths = boot(logr, p[0], rng, blk)
            rr = np.diff(np.log(paths), axis=1)
            cc = np.r_[0.0, 0.0]
            cs2 = np.c_[np.zeros(paths.shape[0]), np.cumsum(rr, axis=1)]
            rq2 = cs2[:, q:] - cs2[:, :-q]
            nulls.append(float(np.median(rq2.var(axis=1, ddof=1) / (q * rr.var(axis=1, ddof=1)))))
        print(f"  VR({q:2d}) = {vr:.3f}   零模型 iid {nulls[0]:.3f} / b20 {nulls[1]:.3f}")

    g = 0.05
    c = np.floor(p / g)
    ch = np.flatnonzero(c[1:] != c[:-1])
    bounds = np.r_[-1, ch, len(p) - 1]
    lens = np.diff(bounds) - 1
    full = sorted(((int(lens[k]), int(bounds[k] + 1)) for k in range(1, len(lens) - 1)),
                  reverse=True)
    print(f"\n  最长停留（0.05 元格，宽 {0.05/np.median(p)*100:.0f}%）：")
    for n_d, a0 in full[:5]:
        e0 = min(a0 + n_d - 1, len(p) - 1)
        print(f"    {str(d.date.iloc[a0])[:10]} → {str(d.date.iloc[e0])[:10]}  {n_d:3d} 日"
              f"   区间 {c[a0]*g:.2f}–{(c[a0]+1)*g:.2f}")


if __name__ == "__main__":
    main()
