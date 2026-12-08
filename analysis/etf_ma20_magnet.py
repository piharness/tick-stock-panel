"""把「区间磁吸」搬到 20 日线（MA20）级别：价格是不是围着 20 日均线动？

上一稿（`etf_band_magnet.md`）否证的是**固定数字格子**（0.01/0.05/0.10/0.50 元）。
20 日线是另一类锚：它**每天在动**，且是市场共识最集中的参照。本稿测三条：

  M1 拉回力   次日收益对 gap = log(MA20/close) 的敏感度。
              β > 0 且显著 = 偏离越大、回拉越强 = 价格围着 MA20 动（真正的"磁吸"）
  M2 占位     |gap| 落在 x 以内的天数占比 / 穿越 MA20 的频率 / 单侧停留时长，与零模型比
  M3 区间持留 用 t 前 20 日的收盘高低点当区间，看 t+1..t+20 是否留在里面
              —— 这是原句「这段时间在这个区间，接下来一直围着它动」最直译的检验

零模型两套（同一只 ETF 的收益）：
  iid  完全打乱（B=1）—— MA20 记忆必被毁
  B=60 循环块 bootstrap —— 保住月内结构，作为"保守"对照
MA20 是 20 日窗口，B=20 的零模型会把它原封不动复制下来（上一稿 §9 已声明对该尺度是盲的），
所以这里不能用 B=20。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from analysis.etf_band_magnet import OUT, load  # noqa: E402

NPATH = 200
WIN = 20


def sim_paths(r: np.ndarray, p0: float, rng, block: int) -> np.ndarray:
    T = len(r)
    nb = int(np.ceil(T / block))
    st = rng.integers(0, T, size=(NPATH, nb))
    ii = (st[:, :, None] + np.arange(block)[None, None, :]) % T
    ii = ii.reshape(NPATH, -1)[:, :T]
    return p0 * np.exp(np.cumsum(r[ii], axis=1))


def ma_gap(p: np.ndarray, win: int = WIN) -> np.ndarray:
    ma = pd.Series(p).rolling(win).mean().to_numpy()
    return np.log(ma) - np.log(p)      # >0 = 价格在 20 日线下方


def nw_t(y: np.ndarray, x: np.ndarray, lag: int = 20) -> tuple[float, float]:
    """单变量 OLS + Newey-West t（lag=20 覆盖一个 MA 窗口）。"""
    n = len(y)
    X = np.c_[np.ones(n), x]
    XtX_inv = np.linalg.pinv(X.T @ X)
    b = XtX_inv @ X.T @ y
    e = y - X @ b
    eX = X * e[:, None]
    S = eX.T @ eX
    for l in range(1, lag + 1):
        w = 1.0 - l / (lag + 1.0)
        S += w * (eX[l:].T @ eX[:-l])
    V = XtX_inv @ S @ XtX_inv
    se = np.sqrt(max(V[1, 1], 1e-24))
    return float(b[1]), float(b[1] / se)


def m3_paired(p: np.ndarray, logr: np.ndarray, rng, block: int, stride: int = 3,
              npair: int = 150) -> tuple[float, list]:
    """配对条件检验：锚点 t 的区间由**观测的**前 20 日收盘高低点给定，
    从这个 p_t 出发用同一只 ETF 的收益重抽未来 20 日，看是否全程留在区间内。

    与「拿模拟路径自己的前 20 日当区间」相比，这才是原句的直译：
    **这段区间是既成事实，接下来会不会一直在里面。**
    """
    T = len(p)
    w = sliding_window_view(p, WIN)
    lo, hi = w.min(axis=1), w.max(axis=1)          # 索引 t-19 … t 对应 w[t-19]
    pool = logr
    hits, info = [], []
    for t in range(WIN - 1 + (WIN if T > 3 * WIN else 1), T - WIN, stride):
        b_lo, b_hi = lo[t - WIN + 1], hi[t - WIN + 1]
        if not (b_hi > b_lo):
            continue
        k = len(pool)
        if block == 1:
            idx = rng.integers(0, k, size=(npair, WIN))
        else:
            st = rng.integers(0, k, size=(npair, int(np.ceil(WIN / block))))
            idx = (st[:, :, None] + np.arange(block)[None, None, :]) % k
            idx = idx.reshape(npair, -1)[:, :WIN]
        path = p[t] * np.exp(np.cumsum(pool[idx], axis=1))
        ok = (path <= b_hi).all(axis=1) & (path >= b_lo).all(axis=1)
        hits.append(ok.mean())
        info.append((b_hi - b_lo) / p[t])
    return (float(np.mean(hits)) if hits else np.nan), info


def side_runs(g: np.ndarray) -> tuple[int, np.ndarray]:
    s = (g > 0).astype(np.int8)
    ch = np.flatnonzero(s[1:] != s[:-1])
    b = np.r_[-1, ch, len(s) - 1]
    l = np.diff(b) - 1
    return len(ch), l[1:-1] if len(l) > 2 else np.array([], dtype=int)


def main() -> None:
    data = load()
    rng = np.random.default_rng(20261208)
    rows, rets, betas, buckets = [], [], [], []

    for sym, d in data.items():
        p = d.close.to_numpy(float)
        _w = sliding_window_view(p, WIN)
        lo_obs, hi_obs = _w.min(axis=1), _w.max(axis=1)
        logr = np.diff(np.log(p))
        logr[np.abs(logr) > 0.15] = 0.0
        g = ma_gap(p)[WIN:]                       # gap_t，t = 20 … T-1
        f1 = logr[WIN:]                           # r_{t+1}
        cs = np.r_[0.0, np.cumsum(logr)]
        f20 = cs[WIN + WIN:] - cs[WIN:-WIN]        # t→t+20 的累计收益，长度 T-20-20
        m = min(len(g), len(f1), len(f20))
        g, f1, f20 = g[:m], f1[:m], f20[:m]
        ok = np.isfinite(g)
        g, f1, f20 = g[ok], f1[ok], f20[ok]
        sig = float(np.nanmedian(pd.Series(logr).rolling(60).std()))

        # M1 拉回力：次日 / 20 日
        b1, t1 = nw_t(f1, g)
        b20, t20 = nw_t(f20, g)
        betas.append(dict(symbol=sym, beta=b1, t=t1, beta20=b20, t20=t20))
        if len(g) > 300:
            q = pd.qcut(g, 5, labels=False, duplicates="drop")
            for k in range(5):
                mm = q == k
                buckets.append(dict(symbol=sym, q=k, ret_bp=float(np.mean(f1[mm])) * 1e4,
                                    ret20_bp=float(np.mean(f20[mm])) * 1e4,
                                    gap_med=float(np.median(g[mm]))))

        # 观测统计
        c_side, dwell = side_runs(g)
        obs_cross = c_side / (len(g) - 1)
        obs_occ = {x: float(np.mean(np.abs(g) <= x)) for x in (0.01, 0.02, 0.04)}
        obs_p90 = float(np.percentile(dwell, 90)) if dwell.size else np.nan
        obs_max = int(dwell.max()) if dwell.size else 0

        for block in (1, 60):
            paths = sim_paths(logr, p[0], rng, block)
            ma = pd.DataFrame(paths.T).rolling(WIN).mean().to_numpy().T
            gg = (np.log(ma) - np.log(paths))[:, WIN:]
            mm2 = min(gg.shape[1], len(g))
            gg = gg[:, :mm2]
            cc = (np.diff((gg > 0).astype(np.int8), axis=1) != 0).sum(axis=1) / gg.shape[1]
            occ = {x: (np.abs(gg) <= x).mean(axis=1) for x in (0.01, 0.02, 0.04)}
            dw = []
            for i in range(gg.shape[0]):
                _, l = side_runs(gg[i])
                if l.size:
                    dw.append((float(np.percentile(l, 90)), int(l.max())))
            rows.append(dict(
                symbol=sym, block=block, n=len(g),
                obs_cross=obs_cross, null_cross=float(np.median(cc)),
                obs_occ1=obs_occ[0.01], null_occ1=float(np.median(occ[0.01])),
                obs_occ2=obs_occ[0.02], null_occ2=float(np.median(occ[0.02])),
                obs_occ4=obs_occ[0.04], null_occ4=float(np.median(occ[0.04])),
                obs_p90=obs_p90, null_p90=float(np.median([x[0] for x in dw])),
                obs_max=obs_max, null_max=float(np.median([x[1] for x in dw])),
            ))

        # M3 20 日区间持留：观测 vs 两套零模型（锚点与区间完全配对）
        obs_ok, obs_w, vr_h, vr_b = [], [], [], []
        for t in range(2 * WIN - 1, len(p) - WIN, 3):
            b_lo, b_hi = lo_obs[t - WIN + 1], hi_obs[t - WIN + 1]
            if not (b_hi > b_lo):
                continue
            fut = p[t + 1: t + 1 + WIN]
            held = bool((fut <= b_hi).all() and (fut >= b_lo).all())
            obs_ok.append(held)
            obs_w.append((b_hi - b_lo) / p[t] / sig)
            vp, vf = float(np.std(logr[max(t - WIN, 0):t])), float(np.std(logr[t:t + WIN]))
            if vp > 0 and vf > 0:
                (vr_h if held else vr_b).append(vf / vp)
        _, info = m3_paired(p, logr, rng, block=1)
        r_iid, _ = m3_paired(p, logr, rng, block=1)
        r_b5, _ = m3_paired(p, logr, rng, block=5)
        r_b20, _ = m3_paired(p, logr, rng, block=20)
        rets.append(dict(symbol=sym, obs=float(np.mean(obs_ok)) if obs_ok else np.nan,
                         vr_hold=float(np.median(vr_h)) if vr_h else np.nan,
                         vr_break=float(np.median(vr_b)) if vr_b else np.nan,
                         null_iid=r_iid, null_b5=r_b5, null_b20=r_b20,
                         w_med=float(np.median(obs_w)) if obs_w else np.nan,
                         n=len(obs_ok)))

    df = pd.DataFrame(rows)
    mt = pd.DataFrame(rets)
    bt = pd.DataFrame(betas)
    bk = pd.DataFrame(buckets)

    pd.set_option("display.width", 200)
    print(f"样本 {len(data)} 只\n")
    print("=== M1 收益 ~ gap(MA20−价格) 的 β（Newey-West t，lag=20）===")
    for col, tc, lab in (("beta", "t", "次日"), ("beta20", "t20", "未来 20 日")):
        fama = bt[col].mean() / (bt[col].std(ddof=1) / np.sqrt(len(bt)))
        print(f"{lab}: 每只 β 中位 {bt[col].median():+.3f}；β>0 占 {(bt[col]>0).mean():.2f}；"
              f"跨只均值 {bt[col].mean():+.3f}，Fama-MacBeth t = {fama:+.2f}")
    fama = bt.beta20.mean() / (bt.beta20.std(ddof=1) / np.sqrt(len(bt)))

    print("\n=== M1b 按 gap 五分位看次日收益（bp，跨只中位）===")
    qm = bk.groupby("q").agg(gap_med=("gap_med", "median"), ret_bp=("ret_bp", "median"),
                             ret20_bp=("ret20_bp", "median"), n=("symbol", "size"))
    for c in ("ret_bp", "ret20_bp"):
        qm["t_" + c] = bk.groupby("q")[c].apply(
            lambda s: s.mean() / (s.std(ddof=1) / np.sqrt(len(s))))
    print(qm.round(2).to_string())

    for block, lab in ((1, "iid 打乱"), (60, "块长 60")):
        sub = df[df.block == block]
        print(f"\n=== M2 MA20 占位 / 穿越 / 单侧停留（零模型：{lab}）===")
        t = sub.drop(columns=["symbol"]).agg(["median", "mean"]).round(4)
        print(t.loc[:, ["obs_cross", "null_cross", "obs_occ1", "null_occ1",
                        "obs_occ2", "null_occ2", "obs_occ4", "null_occ4",
                        "obs_p90", "null_p90", "obs_max", "null_max"]].to_string())

    print("\n=== M3 前 20 日高低点当区间，后 20 日全程留在其中的比例（配对锚点）===")
    print(f"观测 {mt.obs.median():.4f}；零模型 iid {mt.null_iid.median():.4f}"
          f"（差 {(mt.obs-mt.null_iid).median()*100:+.2f}pp，更高者 {(mt.obs>mt.null_iid).mean():.2f}）；"
          f"块长 5 {mt.null_b5.median():.4f}（差 {(mt.obs-mt.null_b5).median()*100:+.2f}pp，"
          f"更高者 {(mt.obs>mt.null_b5).mean():.2f}）；"
          f"块长 20 {mt.null_b20.median():.4f}（差 {(mt.obs-mt.null_b20).median()*100:+.2f}pp，"
          f"更高者 {(mt.obs>mt.null_b20).mean():.2f}）")
    print(f"破区间当口：后 20 日/前 20 日波动比 中位 {mt.vr_break.median():.2f}；"
          f"区间延续的当口 {mt.vr_hold.median():.2f}（<1 = 波动收敛）")
    print(f"区间宽度中位 {mt.w_med.median():.1f}σ；观测持留率与区间宽度的相关 "
          f"{np.corrcoef(mt.w_med, mt.obs)[0,1]:+.2f}")
    # 按区间宽度分桶：如果「留在里面」是宽度（波动率）决定的，桶内观测应与零模型重合
    mt["wbin"] = pd.qcut(mt.w_med, 4, labels=["窄", "偏窄", "偏宽", "宽"])
    print(mt.groupby("wbin", observed=True).agg(
        n=("obs", "size"), w=("w_med", "median"), obs=("obs", "median"),
        iid=("null_iid", "median"), b5=("null_b5", "median"),
        b20=("null_b20", "median")).round(3).to_string())

    json.dump(dict(
        n=len(data), beta_med=float(bt.beta.median()), beta_pos=float((bt.beta > 0).mean()),
        fm_t=float(fama), quint=qm.reset_index().to_dict("records"),
        M2={str(b): df[df.block == b].median(numeric_only=True).to_dict() for b in (1, 60)},
        M3={"obs": float(mt.obs.median()), "iid": float(mt.null_iid.median()),
            "vr_break": float(mt.vr_break.median()), "vr_hold": float(mt.vr_hold.median()),
            "b5": float(mt.null_b5.median()), "b20": float(mt.null_b20.median()), "w_med": float(mt.w_med.median())},
    ), open(OUT / "ma20.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    df.to_parquet(OUT / "ma20_stats.parquet", index=False)
    bt.to_parquet(OUT / "ma20_beta.parquet", index=False)


if __name__ == "__main__":
    main()
