"""民间"日内高低点"窍门的实证检验。

检验对象（来自淘股吧/东财/雪球/聚宽等流传的说法）：
A. 日内最高/最低点出现在哪个 5 分钟 bar —— 无条件分布 + 分年稳定性
B. 条件概率：给定开盘 30 分钟形态，全天极值是否已经出现（可交易性）
C. 机械回测四条民间时间规则（倒T/正T），扣 12bp 往返
D. "乖离均价线(VWAP)超 3% 必回归"是否成立

输出：data/.scratch/quant_shift/folklore.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "quant_shift"
files = sorted((ROOT / "data" / "kline_5min").glob("date=*/part.parquet"))

hi_cnt = np.zeros(48)
lo_cnt = np.zeros(48)
hi_cnt_y = {y: np.zeros(48) for y in (2024, 2025, 2026)}
lo_cnt_y = {y: np.zeros(48) for y in (2024, 2025, 2026)}

# B: 开盘 30 分钟形态 → 极值已现
cond = {("hi", "first_up"): [0, 0], ("hi", "first_dn"): [0, 0],
        ("hi", "rise"): [0, 0], ("hi", "fall"): [0, 0],
        ("lo", "first_up"): [0, 0], ("lo", "first_dn"): [0, 0],
        ("lo", "rise"): [0, 0], ("lo", "fall"): [0, 0]}

RULES = [("倒T 9:35卖14:30买", 1, 42), ("倒T 10:00卖14:30买", 6, 42),
         ("倒T 13:00卖14:30买", 24, 42), ("正T 9:40买10:00卖", 2, 6),
         ("正T 13:30买14:30卖", 30, 42)]
rule_acc = {n: [] for n, _, _ in RULES}

# D: VWAP 乖离
dev = {0.01: [0, 0.0], 0.02: [0, 0.0], 0.03: [0, 0.0]}
dev_up = {k: [0, 0.0] for k in dev}
dev_dn = {k: [0, 0.0] for k in dev}

for k, f in enumerate(files):
    day = f.parent.name.split("=")[1]
    yr = int(day[:4])
    try:
        df = pl.read_parquet(f, columns=["symbol", "datetime", "open", "high", "low", "close", "volume", "amount"])
    except Exception:  # noqa: BLE001
        continue
    cntg = df.group_by("symbol").len().filter(pl.col("len") == 48).select("symbol")
    if cntg.height < 2000:
        continue
    df = df.join(cntg, on="symbol").sort(["symbol", "datetime"])
    N = df["symbol"].n_unique()
    O = df["open"].to_numpy().reshape(N, 48).astype(float)
    H = df["high"].to_numpy().reshape(N, 48).astype(float)
    L = df["low"].to_numpy().reshape(N, 48).astype(float)
    C = df["close"].to_numpy().reshape(N, 48).astype(float)
    A = df["amount"].to_numpy().reshape(N, 48).astype(float)
    V = df["volume"].to_numpy().reshape(N, 48).astype(float)

    ok = (O[:, 0] > 0) & np.isfinite(C).all(1) & (C.min(1) > 0)
    ok &= (C.max(1) - C.min(1)) / C.mean(1) < 0.35
    if ok.sum() < 500:
        continue
    O, H, L, C, A, V = O[ok], H[ok], L[ok], C[ok], A[ok], V[ok]
    N = C.shape[0]

    # A: 极值所在 bar
    ih = H.argmax(1)
    il = L.argmin(1)
    np.add.at(hi_cnt, ih, 1)
    np.add.at(lo_cnt, il, 1)
    if yr in hi_cnt_y:
        np.add.at(hi_cnt_y[yr], ih, 1)
        np.add.at(lo_cnt_y[yr], il, 1)

    # B: 条件 —— 极值是否落在前 6 根
    r30 = C[:, 5] / O[:, 0] - 1.0
    gap = O[:, 0] / C[:, 0] - 1.0  # 近似开盘相对前收：用首根 bar 的自身变化代替
    hi_in30 = ih <= 5
    lo_in30 = il <= 5
    up = r30 > 0
    for lbl, m in (("rise", up), ("fall", ~up)):
        cond[("hi", lbl)][0] += int(hi_in30[m].sum())
        cond[("hi", lbl)][1] += int(m.sum())
        cond[("lo", lbl)][0] += int(lo_in30[m].sum())
        cond[("lo", lbl)][1] += int(m.sum())
    gup = O[:, 0] > C[:, 0] * 0 + O[:, 0]  # placeholder
    # gap 用首根 bar 的 close/open 无法得到隔夜缺口，改用首根 bar 方向替代
    first_up = C[:, 0] > O[:, 0]
    for lbl, m in (("first_up", first_up), ("first_dn", ~first_up)):
        cond[("hi", lbl)][0] += int(hi_in30[m].sum())
        cond[("hi", lbl)][1] += int(m.sum())
        cond[("lo", lbl)][0] += int(lo_in30[m].sum())
        cond[("lo", lbl)][1] += int(m.sum())

    # C: 机械规则
    for name, bi, si in RULES:
        pnl = (C[:, si] / C[:, bi] - 1.0) * 1e4 - 12.0
        rule_acc[name].append(pnl[np.isfinite(pnl)])

    # D: VWAP 乖离后的 30 分钟收益
    cumA = np.cumsum(A, axis=1)
    cumV = np.cumsum(V, axis=1)
    vwap = np.where(cumV > 0, cumA / (100.0 * np.where(cumV > 0, cumV, 1)), np.nan)
    xv = C / vwap - 1.0
    for th in dev:
        # 第 t 根偏离超阈值，看 t+6 相对 t 的收益
        for t in range(6, 42):
            m = np.abs(xv[:, t]) > th
            if m.sum() == 0:
                continue
            fwd = (C[:, t + 6] / C[:, t] - 1.0) * 1e4
            valid = m & np.isfinite(fwd)
            if valid.sum() == 0:
                continue
            # 回归 = 反向收益：偏离为正时，未来应为负
            signed = np.where(xv[:, t] > 0, -fwd, fwd)
            sv = signed[valid]
            dev[th][0] += int(sv.size)
            dev[th][1] += float(np.nansum(sv))
            if xv[:, t][valid].mean() > 0:
                dev_up[th][0] += int(sv.size); dev_up[th][1] += float(np.nansum(sv))
            else:
                dev_dn[th][0] += int(sv.size); dev_dn[th][1] += float(np.nansum(sv))
    if k % 100 == 0:
        print("day", day, flush=True)

labels = ["09:35", "09:40", "09:45", "09:50", "09:55", "10:00", "10:05", "10:10", "10:15", "10:20",
          "10:25", "10:30", "10:35", "10:40", "10:45", "10:50", "10:55", "11:00", "11:05", "11:10",
          "11:15", "11:20", "11:25", "11:30", "13:05", "13:10", "13:15", "13:20", "13:25", "13:30",
          "13:35", "13:40", "13:45", "13:50", "13:55", "14:00", "14:05", "14:10", "14:15", "14:20",
          "14:25", "14:30", "14:35", "14:40", "14:45", "14:50", "14:55", "15:00"]

print("\n=== A. 日内最高/最低点所在 5 分钟 bar 的分布（%）===")
print("bar      最高点   最低点")
for i in range(48):
    if hi_cnt[i] or lo_cnt[i]:
        print(f"{labels[i]}  {100*hi_cnt[i]/hi_cnt.sum():5.2f}  {100*lo_cnt[i]/lo_cnt.sum():5.2f}")

print("\n=== 前三名 ===")
for tag, arr in (("最高点", hi_cnt), ("最低点", lo_cnt)):
    idx = np.argsort(arr)[::-1][:3]
    print(tag, [(labels[i], round(100 * arr[i] / arr.sum(), 2)) for i in idx])

print("\n=== 分年（最高点前 3 名）===")
for y, arr in hi_cnt_y.items():
    idx = np.argsort(arr)[::-1][:3]
    print(y, [(labels[i], round(100 * arr[i] / arr.sum(), 2)) for i in idx])

print("\n=== B. 条件概率：开盘 30 分钟内已出极值 ===")
for (side, lbl), (a, b) in cond.items():
    if b:
        print(f"  {side} {'已现' if lbl else ''} {lbl:>7}: {100*a/b:5.1f}%  (n={b})")

print("\n=== C. 机械规则（扣 12bp 往返，单位 bp）===")
rules_out = {}
for name, acc in rule_acc.items():
    v = np.concatenate(acc)
    if v.size == 0:
        continue
    rules_out[name] = {"n": int(v.size), "mean": float(v.mean()), "median": float(np.median(v)),
                       "win": float((v > 0).mean())}
    print(f"  {name:<22} n={v.size:>8}  mean={v.mean():+7.2f}  med={np.median(v):+7.2f}  胜率={100*(v>0).mean():5.1f}%")

print("\n=== D. VWAP 乖离后 6 根 bar 的反向收益（bp，正=回归）===")
dev_out = {}
for th, (n, s) in dev.items():
    if n:
        up = dev_up[th][1] / dev_up[th][0] if dev_up[th][0] else float("nan")
        dn = dev_dn[th][1] / dev_dn[th][0] if dev_dn[th][0] else float("nan")
        dev_out[str(th)] = {"n": n, "mean_revert_bp": s / n, "up": up, "dn": dn}
        print(f"  |dev|>{th:.0%}: n={n:>9}  回归={s/n:+6.2f}bp  (上偏 {up:+.2f} / 下偏 {dn:+.2f})")

res = {
    "labels": labels,
    "hi_pct": (100 * hi_cnt / hi_cnt.sum()).tolist(),
    "lo_pct": (100 * lo_cnt / lo_cnt.sum()).tolist(),
    "hi_by_year": {str(y): (100 * a / a.sum()).tolist() for y, a in hi_cnt_y.items()},
    "cond": {f"{s}|{l}": (a / b if b else None) for (s, l), (a, b) in cond.items()},
    "rules": rules_out,
    "vwap_dev": dev_out,
}
(OUT / "folklore.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
print("\nwrote")
