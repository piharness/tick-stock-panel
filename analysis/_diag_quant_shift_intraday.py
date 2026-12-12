"""量化时代 A 股日内结构迁移 —— 5 分钟日内部分（2024-09 ~ 2026-12）。

数据：data/kline_5min/date=YYYY-MM-DD/part.parquet（48 根/日，5579 只）
逐日横截面统计，再按季度聚合。

指标（每日一个横截面中位/均值，股票日为单位）：
- rho1        5min 收益一阶自相关（反转强度，越负=反转越强）
- kurt        5min 收益峰度中位（厚尾/脉冲）
- zero_share  零收益 bar 占比（流动性厚度）
- pl_ratio    Σ|r| / 振幅（路径曲折度：来回次数）
- spike       max|r| / Σ|r|（单根脉冲集中度）
- open30_share / close30_share  前/后 6 根 |r| 占比（U 型陡峭度）
- cs_corr     5min 收益横截面平均成对相关（同质化，等权组合方差法）
- r2_open30   全天收益对前 30 分钟收益的横截面 R²（开盘定价完成度）
- tmax_pos    日内最高点所在 bar 序号的横截面中位（1..48）
- amt_close15 最后 3 根成交额占比

输出：data/.scratch/quant_shift/intraday_5min_by_day.jsonl
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "quant_shift"
OUT.mkdir(parents=True, exist_ok=True)

files = sorted((ROOT / "data" / "kline_5min").glob("date=*/part.parquet"))
limit = int(sys.argv[1]) if len(sys.argv) > 1 else 0
if limit:
    files = files[:limit]
print(f"{len(files)} files", flush=True)

# 固定股票池（2024-11-06 就有数据的那批，用于剔除样本扩张干扰）
pool_path = OUT / "fixed_pool.json"
fixed_pool = set(json.loads(pool_path.read_text())) if pool_path.exists() else None
if fixed_pool:
    print(f"fixed pool {len(fixed_pool)}", flush=True)

out_path = OUT / ("intraday_5min_by_day_fixed.jsonl" if fixed_pool else "intraday_5min_by_day_full.jsonl")
recs = []
for k, f in enumerate(files):
    day = f.parent.name.split("=")[1]
    try:
        df = pl.read_parquet(
            f, columns=["symbol", "datetime", "open", "high", "low", "close", "amount"]
        )
    except Exception as e:  # noqa: BLE001
        print("SKIP", day, e, flush=True)
        continue
    if df.height == 0:
        continue
    cnt = df.group_by("symbol").len().filter(pl.col("len") == 48).select("symbol")
    if fixed_pool:
        cnt = cnt.filter(pl.col("symbol").is_in(list(fixed_pool)))
    if cnt.height < 2000:  # 2024-10 之前覆盖只有个位数~千余只，不可比
        print("SKIP thin", day, cnt.height, flush=True)
        continue
    df = df.join(cnt, on="symbol").sort(["symbol", "datetime"])
    N = df["symbol"].n_unique()
    O = df["open"].to_numpy().reshape(N, 48).astype("float64")
    C = df["close"].to_numpy().reshape(N, 48).astype("float64")
    A = df["amount"].to_numpy().reshape(N, 48).astype("float64")

    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.diff(C, axis=1) / C[:, :-1]  # N x 47
    ok = (
        np.isfinite(r).all(1)
        & (O[:, 0] > 0)
        & (r.std(1) > 0)
        & ((C.max(1) - C.min(1)) / C.mean(1) < 0.35)  # 剔除异常跳变
    )
    r = r[ok]
    C = C[ok]
    O = O[ok]
    A = A[ok]
    N = r.shape[0]
    if N < 500:
        print("SKIP ok-thin", day, N, flush=True)
        continue

    mu = r.mean(1, keepdims=True)
    sd = r.std(1, keepdims=True)
    a, b = r[:, :-1], r[:, 1:]
    am, bm = a.mean(1, keepdims=True), b.mean(1, keepdims=True)
    rho1 = np.sum((a - am) * (b - bm), 1) / np.sqrt(
        np.sum((a - am) ** 2, 1) * np.sum((b - bm) ** 2, 1)
    )
    z = (r - mu) / sd
    kurt = np.mean(z**4, 1) - 3.0
    zero_share = np.mean(r == 0, 1)
    absr = np.abs(r)
    pathlen = absr.sum(1)
    amp = (C.max(1) - C.min(1)) / O[:, 0]
    good_amp = amp > 1e-6
    pl_ratio = pathlen[good_amp] / amp[good_amp]
    spike = absr.max(1) / np.where(pathlen > 0, pathlen, np.nan)
    o30 = absr[:, :6].sum(1) / np.where(pathlen > 0, pathlen, np.nan)
    c30 = absr[:, -6:].sum(1) / np.where(pathlen > 0, pathlen, np.nan)

    # 横截面平均成对相关（标准化后列和方差法）
    cs_corr = (np.sum(z.sum(0) ** 2) / r.shape[1] - N) / (N * (N - 1))

    # 剔除等权市场因子后的残余同质化：第一主成分解释比例
    Rres = r - r.mean(0, keepdims=True)
    zr = Rres / np.where(Rres.std(1, keepdims=True) > 0, Rres.std(1, keepdims=True), np.nan)
    zr = np.nan_to_num(zr)
    try:
        sv = np.linalg.svd(zr, compute_uv=False)
        pc1_share = float(sv[0] ** 2 / (zr.shape[1] * N))
    except Exception:  # noqa: BLE001
        pc1_share = float("nan")

    # 脉冲-回复：个股自身 |r| top1% 的 bar，下一根的回复比
    thr = np.quantile(np.abs(r), 0.99, axis=1, keepdims=True)
    hit = (np.abs(r[:, :-1]) >= thr) & (np.abs(r[:, :-1]) > 0)
    nxt = r[:, 1:]
    if hit.sum() > 100:
        rev = -nxt[hit] / r[:, :-1][hit]
        rev = rev[np.isfinite(rev)]
        pulse_rev = float(np.median(rev)) if rev.size else float("nan")
    else:
        pulse_rev = float("nan")

    # 开盘 30 分钟对全天的横截面解释力（原值与去市场因子后的残差版）
    full = C[:, -1] / O[:, 0] - 1.0
    first30 = C[:, 5] / O[:, 0] - 1.0
    m1, m2 = full.mean(), first30.mean()
    cov = np.mean((full - m1) * (first30 - m2))
    r2 = cov**2 / (np.var(full) * np.var(first30))
    fr = full - m1
    f30r = first30 - m2
    covr = np.mean(fr * f30r)
    r2_resid = covr**2 / (np.var(fr) * np.var(f30r))

    tmax = np.argmax(C, axis=1) + 1
    amt_last3 = A[:, -3:].sum(1) / np.where(A.sum(1) > 0, A.sum(1), np.nan)
    amt_first6 = A[:, :6].sum(1) / np.where(A.sum(1) > 0, A.sum(1), np.nan)

    # 成交额五分位内的 rho1 / pl_ratio
    tot = A.sum(1)
    order = np.argsort(tot)
    cut = np.array_split(order, 5)
    rho_q = [float(np.nanmedian(rho1[ix])) for ix in cut]
    to_q = [float(np.nanmedian(tot[ix])) for ix in cut]

    rec = {
        "day": day,
        "q": f"{day[:4]}Q{(int(day[5:7]) - 1) // 3 + 1}",
        "n": int(N),
        "rho1": float(np.nanmedian(rho1)),
        "kurt": float(np.nanmedian(kurt)),
        "zero_share": float(np.nanmedian(zero_share)),
        "pl_ratio": float(np.nanmedian(pl_ratio)),
        "spike": float(np.nanmedian(spike)),
        "open30": float(np.nanmedian(o30)),
        "close30": float(np.nanmedian(c30)),
        "cs_corr": float(cs_corr),
        "pc1_resid": pc1_share,
        "pulse_rev": pulse_rev,
        "r2_open30": float(r2),
        "r2_open30_resid": float(r2_resid),
        "rho1_q1": rho_q[0], "rho1_q5": rho_q[4],
        "to_q5_yi": 1e-8 * to_q[4], "to_q1_yi": 1e-8 * to_q[0],
        "tmax_med": float(np.median(tmax)),
        "amt_close15": float(np.nanmedian(amt_last3)),
        "amt_open30": float(np.nanmedian(amt_first6)),
        "amp_med": float(np.median(amp)),
    }
    recs.append(rec)
    if k % 20 == 0:
        print(day, rec["n"], f"rho1={rec['rho1']:.4f} cscorr={rec['cs_corr']:.4f}", flush=True)

with out_path.open("w", encoding="utf-8") as fh:
    for rec in recs:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
print("wrote", out_path, len(recs), flush=True)
