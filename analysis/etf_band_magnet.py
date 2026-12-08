"""行业 ETF 有没有「数字区间磁吸」？—— 区间粘性 / 回轨 / 整数关口 / 破区间方式

问题（用户原话）：一旦这段时间在某个数字区间，除非外部干涉，价格就一直围着它动。

拆成四个可证伪的读数，任何一个不成立都能否掉它：

  T1 粘性   同一价格格子里连续停留的天数，是否显著长于「同一只 ETF、同一段收益、
            打乱顺序」的零模型？零模型保住波动率、厚尾、波动聚集、漂移，只毁掉
            序列记忆 —— 所以 T1 测的是「记忆」，不是「波动小」。
  T2 回轨   价格离开格子以后，是否比零模型更常回到**原来那个格子**？
            「围着它运动」的充要条件是这个，不是「不动」。
  T3 数字   格子边界落在整十/整五（1.00 / 1.05 / 1.50）时，穿越次数是否少于
            相位错开半格（0.025 / 0.075）的同一批路径？平移不变性下期望差 = 0，
            偏离即「数字本身在起作用」。这是唯一能把「数字」和「位置」分开的检验。
  T4 破口   区间都是在什么日子结束的：缓慢磨出去，还是隔夜跳空/大盘冲击一天砸出去？

数据：腾讯不复权日线（`data/.scratch/etf_band/raw/`，2012→2026-12-08，94 只行业 ETF + 4 只宽基）。
必须不复权：复权价的历史价位是今天的坐标系倒推出来的，去处是零，「整数关口」无从谈起。
"""
from __future__ import annotations

import glob
import json
from pathlib import Path

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / ".scratch" / "etf_band" / "raw"
OUT = ROOT / "data" / ".scratch" / "etf_band"
B = 20           # 零模型块长（交易日）
NPATH = 200
MIN_ROWS = 400   # 少于两年不参与：那可能只是上市首年的单边行情
MAX_JUMP = 0.15  # |日收益| > 15% 视为分红/拆分/异常，从收益里抹掉

GRIDS = [
    ("0.01元", 0.01, 0.0, 0.005),
    ("0.05元", 0.05, 0.0, 0.025),
    ("0.10元", 0.10, 0.0, 0.050),
    ("0.50元", 0.50, 0.0, 0.250),
]


def load() -> dict[str, pd.DataFrame]:
    out = {}
    for f in sorted(glob.glob(str(RAW / "*.parquet"))):
        sym = Path(f).stem
        d = pd.read_parquet(f).sort_values("date").drop_duplicates("date")
        d = d[d.close > 0].reset_index(drop=True)
        if len(d) >= MIN_ROWS:
            out[sym] = d
    return out


def cells_of(p: np.ndarray, g: float, phase: float) -> np.ndarray:
    return np.floor((p - phase) / g).astype(np.int64)


def run_lengths(c: np.ndarray) -> tuple[int, np.ndarray, np.ndarray]:
    """(换格次数, 完整 run 长度, run 起点索引)"""
    ch = np.flatnonzero(c[1:] != c[:-1])
    bounds = np.r_[-1, ch, len(c) - 1]
    lens = np.diff(bounds) - 1
    return len(ch), lens[1:-1], bounds[1:-1] + 1


def boot(logr: np.ndarray, p0: float, rng) -> tuple[np.ndarray, np.ndarray]:
    T = len(logr)
    nb = int(np.ceil(T / B))
    starts = rng.integers(0, T, size=(NPATH, nb))
    idx = (starts[:, :, None] + np.arange(B)[None, None, :]) % T
    idx = idx.reshape(NPATH, -1)[:, :T]
    return idx, p0 * np.exp(np.cumsum(logr[idx], axis=1))


def lens_all(c: np.ndarray, ks=(5, 20, 60)) -> dict:
    """多路径的停留时长分布（观测/零模型同口径）。"""
    med, p90, p99, mx = [], [], [], []
    sur = {k: [] for k in ks}
    for i in range(c.shape[0]):
        _, l, _ = run_lengths(c[i])
        if not l.size:
            continue
        med.append(float(np.median(l)))
        p90.append(float(np.percentile(l, 90)))
        p99.append(float(np.percentile(l, 99)))
        mx.append(int(l.max()))
        for k in ks:
            sur[k].append(float((l >= k).mean()))
    return dict(
        med=float(np.median(med)), p90=float(np.median(p90)), p99=float(np.median(p99)),
        mx=float(np.median(mx)),
        **{f"s{k}": float(np.median(v)) for k, v in sur.items()},
    )



def vr_paths(rmat: np.ndarray, qs=(2, 5, 10, 20, 60, 120, 250)) -> dict[int, np.ndarray]:
    """Lo-MacKinlay 方差比（重叠窗口）：VR(q)=Var(r_q)/(q·Var(r_1))，随机游走 = 1。
    VR<1 = 长周期均值回复（「围着某个水平动」的唯一标准读数）。"""
    out = {}
    v1 = rmat.var(axis=1, ddof=1)
    for q in qs:
        if rmat.shape[1] <= q + 5:
            continue
        cs = np.cumsum(rmat, axis=1)
        rq = cs[:, q:] - cs[:, :-q]
        vr = rq.var(axis=1, ddof=1) / (q * v1)
        T = rmat.shape[1]
        out[q] = vr * (T - 1) / (T - q + 1)   # 重叠窗口的无偏修正
    return out


def cross_count(c: np.ndarray) -> np.ndarray:
    return (c[:, 1:] != c[:, :-1]).sum(axis=1)


def back_in_band(c: np.ndarray, ks=(10, 20)) -> dict[int, tuple[float, int]]:
    """离开格子的 t 之后 k 天内，重新回到该格子的比例。返回 {k: (rate, n_exit)}"""
    out = {}
    for k in ks:
        if c.shape[1] <= k + 2:
            out[k] = (np.nan, 0)
            continue
        w = sliding_window_view(c, k + 1, axis=1)[:, :, 1:] == sliding_window_view(c, k + 1, axis=1)[:, :, :1]
        hit = w.any(axis=2)                       # (N, T-k) 位置 t
        cr = c[:, 1:] != c[:, :-1]                # (N, T-1)
        cr = cr[:, : hit.shape[1]]
        vals = hit[cr]
        out[k] = (float(vals.mean()) if vals.size else np.nan, int(vals.size))
    return out



def wide_replication(npath: int = 100) -> pd.DataFrame:
    """一年期全池复制（本地 data/kline_etf_enriched 的 raw_close，1742 只、267 个交易日）。

    用来回答「82 只长面板是不是挑过的」。答案是：换号 —— 所以 §3 的 4% 偏离不能当规律。
    """
    fs = sorted(glob.glob(str(ROOT / "data" / "kline_etf_enriched" / "date=*" / "part.parquet")))
    d = pd.concat([pd.read_parquet(f, columns=["symbol", "date", "raw_close"]) for f in fs])
    d = d.sort_values(["symbol", "date"])
    cnt = d.groupby("symbol").size()
    keep = cnt[cnt >= 260].index
    rng = np.random.default_rng(7)

    def stat1(c):
        ch = np.flatnonzero(c[1:] != c[:-1])
        b = np.r_[-1, ch, len(c) - 1]
        l = np.diff(b) - 1
        l = l[1:-1] if len(l) > 2 else np.array([1])
        return float(np.percentile(l, 90)), int(l.max())

    rows = []
    for sym in keep:
        p = d[d.symbol == sym].raw_close.to_numpy(float)
        if np.any(p <= 0):
            continue
        r = np.diff(np.log(p))
        if np.nanmax(np.abs(r)) > 0.25:      # 分红/拆分/异常跳空，整只剔除
            continue
        T, B = len(r), 20
        st = rng.integers(0, T, size=(npath, int(np.ceil(T / B))))
        ii = (st[:, :, None] + np.arange(B)[None, None, :]) % T
        ii = ii.reshape(npath, -1)[:, :T]
        paths = p[0] * np.exp(np.cumsum(r[ii], axis=1))
        for gw in (0.05, 0.10):
            c = np.floor(p / gw)
            obs = (c[1:] != c[:-1]).sum() / (len(p) - 1)
            cc = np.floor(paths / gw)
            nul = ((cc[:, 1:] != cc[:, :-1]).sum(axis=1)) / T
            o = stat1(c)
            ns = [stat1(cc[i]) for i in range(npath)]
            rows.append(dict(symbol=sym, grid=gw, ratio=obs / nul.mean(),
                             p90=o[0], null_p90=float(np.median([x[0] for x in ns])),
                             mx=o[1], null_mx=float(np.median([x[1] for x in ns]))))
    out = pd.DataFrame(rows)
    out.to_parquet(OUT / "wide_replication.parquet", index=False)
    return out


def main() -> None:
    data = load()
    rng = np.random.default_rng(20261208)
    mkt = data["510300.SH"]
    mkt_ret = pd.Series(np.r_[np.nan, np.diff(np.log(mkt.close.to_numpy(float)))],
                        index=mkt.date.to_numpy())
    shock_thr = float(mkt_ret.abs().quantile(0.90))
    print(f"样本 {len(data)} 只；|HS300 日收益| 上十分位 = {shock_thr:.4f}\n")

    rows, rets, jumps, bands, vrs = [], [], [], [], []
    for sym, d in data.items():
        p = d.close.to_numpy(float)
        logr = np.r_[np.diff(np.log(p))]
        logr[np.abs(logr) > MAX_JUMP] = 0.0
        sig = pd.Series(logr).rolling(60).std().shift(1).to_numpy()
        s_med = float(np.nanmedian(sig))
        idx_b, paths = boot(logr, p[0], rng)   # 一次抽样，四个格子共用（配对）

        for gname, g, ph, ph_off in GRIDS:
            c = cells_of(p, g, ph)
            n_obs, lens, _ = run_lengths(c)
            cpaths = cells_of(paths, g, ph)
            cr_null = cross_count(cpaths) / (paths.shape[1] - 1)
            cr_obs = n_obs / (len(p) - 1)
            # 相位配对：同一批观测路径，边界错开半格
            n_off = run_lengths(cells_of(p, g, ph_off))[0]
            hb = back_in_band(c[None, :])
            hb_null = back_in_band(cpaths)
            dl = lens_all(cpaths)
            rows.append(dict(
                symbol=sym, grid=gname, n_days=len(p),
                band_sigma=g / (float(np.median(p)) * s_med),
                cr_obs=cr_obs, cr_null=float(cr_null.mean()),
                ratio=cr_obs / cr_null.mean() if cr_null.mean() > 0 else np.nan,
                p05=float(np.percentile(cr_null, 5)), p95=float(np.percentile(cr_null, 95)),
                med_dwell=float(np.median(lens)) if lens.size else np.nan,
                p90_dwell=float(np.percentile(lens, 90)) if lens.size else np.nan,
                p99_dwell=float(np.percentile(lens, 99)) if lens.size else np.nan,
                max_dwell=int(lens.max()) if lens.size else 0,
                null_med=dl["med"], null_p90=dl["p90"], null_p99=dl["p99"], null_max=dl["mx"],
                obs_s5=float((lens >= 5).mean()) if lens.size else np.nan,
                obs_s20=float((lens >= 20).mean()) if lens.size else np.nan,
                obs_s60=float((lens >= 60).mean()) if lens.size else np.nan,
                null_s5=dl["s5"], null_s20=dl["s20"], null_s60=dl["s60"],
                d_cross=n_obs - n_off,
            ))
            rets.append(dict(symbol=sym, grid=gname, n_exit=hb[10][1],
                             obs10=hb[10][0], obs20=hb[20][0],
                             null10=hb_null[10][0], null20=hb_null[20][0]))
            if lens.size:
                j = int(np.argmax(lens))
                _, _, starts = run_lengths(c)
                a = starts[j]
                bands.append(dict(symbol=sym, grid=gname, days=int(lens[j]),
                                  lo=float(c[a] * g + ph), hi=float((c[a] + 1) * g + ph),
                                  start=str(d.date.iloc[a]),
                                  end=str(d.date.iloc[min(a + lens[j], len(p) - 1)])))

        # T4：0.05 元格的换格日
        g, ph = 0.05, 0.0
        c = cells_of(p, g, ph)
        ch = np.flatnonzero(c[1:] != c[:-1])
        if len(ch) > 10:
            op = d.open.to_numpy(float)
            og = np.r_[np.nan, np.log(op[1:] / p[:-1])]
            own = np.r_[np.nan, np.diff(np.log(p))]
            mk = mkt_ret.reindex(d.date.to_numpy()).to_numpy()
            ex = ch + 1
            jumps.append(dict(
                symbol=sym, n_exit=len(ex),
                gap_abs_med=float(np.nanmedian(np.abs(og[ex]))),
                own_abs_med=float(np.nanmedian(np.abs(own[ex]))),
                shock_share=float(np.nanmean(np.abs(mk[ex]) >= shock_thr)),
                base_share=float(np.nanmean(np.abs(mk) >= shock_thr)),
                slow=float(np.nanmean((np.abs(own[ex]) < 0.005) & (np.abs(og[ex]) < 0.005))),
                big=float(np.nanmean(np.abs(own[ex]) > 0.02)),
            ))

        vr_o = vr_paths(logr[None, :])
        vr_n = vr_paths(logr[idx_b])
        for q in vr_o:
            vrs.append(dict(symbol=sym, q=q, vr=float(vr_o[q][0]), null=float(np.median(vr_n[q]))))

    df, rt, jp, bd = pd.DataFrame(rows), pd.DataFrame(rets), pd.DataFrame(jumps), pd.DataFrame(bands)
    for _x in (df, rt, jp, bd):
        if "symbol" in _x:
            _x["symbol"] = _x["symbol"].astype(object)
    df.to_parquet(OUT / "stats_cross.parquet", index=False)
    rt.to_parquet(OUT / "stats_back.parquet", index=False)
    jp.to_parquet(OUT / "stats_jump.parquet", index=False)
    bd.to_parquet(OUT / "stats_band.parquet", index=False)
    vd = pd.DataFrame(vrs)
    pd.set_option("display.width", 220)

    df["wbin"] = pd.cut(df.band_sigma, [0, 0.5, 1, 2, 4, 8, 1e9],
                        labels=["<0.5σ", "0.5-1σ", "1-2σ", "2-4σ", "4-8σ", ">8σ"])
    print("=== T1 区间时长：观测 vs 零模型（同波动率、打乱顺序）===")
    t1 = df.groupby("grid").agg(
        n=("ratio", "size"), ratio_med=("ratio", "median"),
        obs_med=("med_dwell", "median"), null_med=("null_med", "median"),
        obs_p90=("p90_dwell", "median"), null_p90=("null_p90", "median"),
        obs_p99=("p99_dwell", "median"), null_p99=("null_p99", "median"),
        obs_max=("max_dwell", "median"), null_max=("null_max", "median"),
        s5=("obs_s5", "median"), n5=("null_s5", "median"),
        s20=("obs_s20", "median"), n20=("null_s20", "median"),
        s60=("obs_s60", "median"), n60=("null_s60", "median"),
        sigma_med=("band_sigma", "median"),
        sticky=("ratio", lambda s: float((s < 1).mean())),
    )
    print(t1.round(3).to_string())

    print("\n=== T1b 按格子宽度的 σ 倍数分组（ratio<1 = 比随机游走更粘）===")
    df["wbin"] = pd.cut(df.band_sigma, [0, 1, 2, 4, 8, 1e9],
                        labels=["<1σ", "1-2σ", "2-4σ", "4-8σ", ">8σ"])
    t1b = df.groupby(["grid", "wbin"], observed=True).agg(
        n=("ratio", "size"), ratio_med=("ratio", "median"),
        obs_p90=("p90_dwell", "median"), null_p90=("null_p90", "median"),
        sticky=("ratio", lambda s: float((s < 1).mean())))
    print(t1b.round(2).to_string())

    # 符号检验：ratio<1 的占比是否显著
    from math import comb
    for gname in df.grid.unique():
        r = df[df.grid == gname].ratio.dropna()
        k, n_ = int((r < 1).sum()), len(r)
        p = sum(comb(n_, i) for i in range(k, n_ + 1)) / 2 ** n_
        print(f"  符号检验 {gname}: {k}/{n_} 只更粘，单边 p={p:.2e}")

    print("\n=== T2 离开后回到原格子（中位数：观测 / 零模型）===")
    _rt = rt[["grid", "obs10", "null10", "obs20", "null20"]].copy()
    t2 = _rt.groupby("grid").median(numeric_only=True)
    t2["n"] = _rt.groupby("grid").size()
    t2["edge10_pp"] = (t2.obs10 - t2.null10) * 100
    t2["edge20_pp"] = (t2.obs20 - t2.null20) * 100
    print(t2.round(3).to_string())

    print("\n=== T3 整数相位 vs 错开半格（换格次数差，平移不变 ⇒ 期望 0）===")
    t3 = df.groupby("grid").agg(n=("ratio", "size"), mean_d=("d_cross", "mean"),
                                share_neg=("d_cross", lambda s: float((s < 0).mean())))
    t3["t"] = df.groupby("grid").d_cross.apply(
        lambda s: s.mean() / (s.std(ddof=1) / np.sqrt(len(s))))
    print(t3.round(2).to_string())

    print("\n=== T4 区间是被什么结束的（0.05 元格）===")
    print(jp.drop(columns="symbol").agg(["median", "mean"]).round(4).to_string())
    print(f"冲击日占比：观测 {jp.shock_share.mean():.3f}，日历基准 {jp.base_share.mean():.3f}")
    print(f"缓慢磨出（当日 |收益| < 0.5% 且隔夜跳空 < 0.5%）：{jp.slow.mean():.3f}")

    print("\n=== T5 方差比 VR(q)：<1 = 长周期回复到某个水平，=1 = 纯随机游走 ===")
    vt = vd.groupby("q").agg(n=("vr", "size"), vr=("vr", "median"), null=("null", "median"),
                             share_lt1=("vr", lambda s: float((s < 1).mean())))
    vt["excess_pp"] = (vt.vr - vt.null) * 100
    print(vt.round(3).to_string())

    print("\n=== 价格水平分布（这决定「一分钱」多宽）===")
    pmed = {k: float(np.median(v.close)) for k, v in data.items()}
    print(f"中位价 {np.median(list(pmed.values())):.3f} 元；"
          f"一分钱 = {100 * 0.01 / np.median(list(pmed.values())):.2f}% 的中位宽度；"
          f"价格 < 0.6 元的占 {np.mean([v < 0.6 for v in pmed.values()]):.2f}")

    print("\n=== T6 一年期全池复制（1313 只，2025-11→2026-12）===")
    wr = wide_replication()
    print(wr.groupby("grid")[["ratio", "p90", "null_p90", "mx", "null_mx"]].median().round(3).to_string())
    print(f"  ratio<1 占比：{wr.groupby('grid').ratio.apply(lambda s: float((s < 1).mean())).round(3).to_dict()}")

    print("\n=== 最长的区间（0.05 元格，按天数）===")
    print(bd[bd.grid == "0.05元"].sort_values("days", ascending=False)
          .head(12)[["symbol", "lo", "hi", "days", "start", "end"]].to_string(index=False))

    json.dump(dict(
        n_symbols=len(data), shock_thr=shock_thr,
        T1=t1.reset_index().to_dict("records"), T1b=t1b.reset_index().astype({"wbin": str}).to_dict("records"),
        T1_by_grid=df.groupby("grid").ratio.median().to_dict(),
        T2=t2.reset_index().to_dict("records"),
        T3=t3.reset_index().to_dict("records"),
        T4={k: float(v) for k, v in jp.drop(columns="symbol").mean().items()},
        T5=vt.reset_index().to_dict("records"),
        T6=wr.groupby("grid")[["ratio", "p90", "null_p90", "mx", "null_mx"]].median().round(3).to_dict("index"),
    ), open(OUT / "result.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
