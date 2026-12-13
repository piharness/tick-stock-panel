"""补充实验：VR 的置换检验 + 标签器翻转率（前视 vs 因果）。

要证的两件事：
1. VR 在 60–250 日的显著性不能只靠 Lo-MacKinlay 的渐近 z（重叠窗口 + 只有 ~24 个
   独立年度）。用符号置换（保留 |r| 路径）给出经验 p 值，并用**非重叠**块再算一遍。
2. 用户说的「昨天说单边、今天变震荡」，是标签器的属性还是市场的属性？
   同一份收盘价、同一个 θ，跑两个标签器：
     naive —— 每天用「到 t 为止」的序列重算 zigzag，取最后一条腿（含未确认的暂定极值）
     causal —— 只用已确认的 pivot，确认日才改口
   比较两者的方向翻转次数。若 naive 远多于 causal，则「伪命题」属于前者。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "regime_falsify"

SYMBOLS = ["000300.SH", "000001.SH", "000905.SH", "399006.SZ"]
THETA = 0.20


def zigzag(px: np.ndarray, theta: float) -> list[dict]:
    piv: list[dict] = []
    if len(px) < 3:
        return piv
    direction = 0
    hi_i, hi_p = 0, px[0]
    lo_i, lo_p = 0, px[0]
    for i in range(1, len(px)):
        p = px[i]
        if p > hi_p:
            hi_i, hi_p = i, p
        if p < lo_p:
            lo_i, lo_p = i, p
        if direction == 0:
            if p >= lo_p * (1 + theta):
                direction = 1
                piv.append({"idx": lo_i, "kind": "L", "conf": i})
                hi_i, hi_p = i, p
            elif p <= hi_p * (1 - theta):
                direction = -1
                piv.append({"idx": hi_i, "kind": "H", "conf": i})
                lo_i, lo_p = i, p
        elif direction == 1:
            if p <= hi_p * (1 - theta):
                piv.append({"idx": hi_i, "kind": "H", "conf": i})
                direction = -1
                lo_i, lo_p = i, p
        else:
            if p >= lo_p * (1 + theta):
                piv.append({"idx": lo_i, "kind": "L", "conf": i})
                direction = 1
                hi_i, hi_p = i, p
    if direction >= 0:
        piv.append({"idx": hi_i, "kind": "H", "conf": None})
    else:
        piv.append({"idx": lo_i, "kind": "L", "conf": None})
    return piv


def legs_direction(px: np.ndarray, theta: float) -> tuple[np.ndarray, np.ndarray]:
    """返回 (causal, naive) 两条逐日方向序列，取值 +1/-1/0。

    causal：最后一个已确认 pivot 是底(+1)还是顶(-1)，形成带内=沿用（不算新状态），
            再加 0.4θ 中性带 → 0。状态只在确认日改变。
    naive ：每天用 px[:t+1] 重算 zigzag，取最后一条腿的方向 —— 最后一条腿的终点
            通常是**未确认**的暂定极值，所以它会随着新高/新低被改写。
    """
    n = len(px)
    piv = zigzag(px, theta)
    causal = np.zeros(n, dtype=int)
    band = 0.4 * theta
    ev = sorted([(p["conf"], p) for p in piv if p["conf"] is not None])
    cur, cur_px, ei = None, None, 0
    for i in range(n):
        while ei < len(ev) and ev[ei][0] == i:
            p = ev[ei][1]
            cur, cur_px = p["kind"], px[p["idx"]]
            ei += 1
        if cur is None:
            causal[i] = 0
            continue
        if cur == "L":
            causal[i] = 1 if px[i] > cur_px * (1 + band) else (0 if px[i] >= cur_px * (1 - band) else -1)
        else:
            causal[i] = -1 if px[i] < cur_px * (1 - band) else (0 if px[i] <= cur_px * (1 + band) else 1)

    naive = np.zeros(n, dtype=int)
    last_kind = None
    for i in range(60, n):
        sub = px[: i + 1]
        p = zigzag(sub, theta)
        if not p:
            continue
        last_kind = p[-1]["kind"]
        naive[i] = 1 if last_kind == "L" else -1
    return causal, naive


def flips(lab: np.ndarray) -> int:
    s = lab[lab != 0]
    return int((np.diff(s) != 0).sum())


def vr(px: np.ndarray, q: int) -> float:
    r = np.diff(np.log(px))
    n = len(r)
    mu = r.mean()
    var1 = float(((r - mu) ** 2).sum()) / (n - 1)
    rc = np.concatenate([[0.0], np.cumsum(r)])
    rq = rc[q:] - rc[:-q]
    m = q * (n - q + 1) * (1.0 - q / n)
    return float(((rq - q * mu) ** 2).sum()) / m / var1


def vr_nonoverlap(px: np.ndarray, q: int) -> float:
    """非重叠：把序列切成 q 日块，比较块方差与日方差的 q 倍。"""
    r = np.diff(np.log(px))
    nb = len(r) // q
    if nb < 4:
        return float("nan")
    blocks = r[: nb * q].reshape(nb, q).sum(axis=1)
    v1 = float(r.var(ddof=1))
    return float(blocks.var(ddof=1) / (q * v1))


def main() -> None:
    prev = json.loads((OUT / "falsify.json").read_text(encoding="utf-8")) if (OUT / "falsify.json").exists() else {}
    res = {}
    rng = np.random.default_rng(20261213)
    for sym in SYMBOLS:
        df = pd.read_parquet(IDX / f"{sym}.parquet").sort_values("date")
        px = df["close"].to_numpy(dtype=float)
        px = px[px > 0]
        r = np.diff(np.log(px))
        sign = np.sign(r)
        sign[sign == 0] = 1.0
        absr = np.abs(r)
        n_shuffle = 400
        v = {}
        for q in (60, 120, 250):
            real = vr(px, q)
            nov = vr_nonoverlap(px, q)
            null = np.empty(n_shuffle)
            for b in range(n_shuffle):
                rs = absr * rng.permutation(sign)
                null[b] = vr(np.exp(np.concatenate([[0.0], np.cumsum(rs)])) * px[0], q)
            v[str(q)] = {
                "vr": round(real, 3),
                "vr_nonoverlap": round(nov, 3) if np.isfinite(nov) else None,
                "null_mean": round(float(null.mean()), 3),
                "null_p95": round(float(np.quantile(null, 0.95)), 3),
                "p_value": round(float((null >= real).mean()), 4),
                "n_independent_blocks": int(len(r) // q),
            }
        causal, naive = legs_direction(px, THETA)
        years = len(px) / 244.0
        res[sym] = {
            "start": str(pd.to_datetime(df["date"].iloc[0]).date()),
            "end": str(pd.to_datetime(df["date"].iloc[-1]).date()),
            "years": round(years, 1),
            "vr_tests": v,
            "labeler": {
                "theta": THETA,
                "causal_flips": flips(causal),
                "causal_flips_per_year": round(flips(causal) / years, 2),
                "naive_flips": flips(naive),
                "naive_flips_per_year": round(flips(naive) / years, 2),
                "ratio": round(flips(naive) / max(flips(causal), 1), 2),
                "causal_zero_share": round(float((causal == 0).mean()), 4),
                "naive_zero_share": round(float((naive == 0).mean()), 4),
                "naive_disagree_share": round(float((naive != causal).mean()), 4),
            },
        }
        print(f"[ok] {sym}", res[sym]["labeler"])
        for q, d in v.items():
            print(f"   q={q}: VR={d['vr']} (非重叠 {d['vr_nonoverlap']}, 零分布均值 {d['null_mean']}, "
                  f"p={d['p_value']}, n_ind={d['n_independent_blocks']})")

    # 汇总：naive 的翻转率 vs causal
    tot_n = sum(r["labeler"]["naive_flips"] for r in res.values())
    tot_c = sum(r["labeler"]["causal_flips"] for r in res.values())
    print(f"\n合计翻转：naive={tot_n}, causal={tot_c}, 倍数={tot_n / max(tot_c,1):.2f}")
    (OUT / "falsify2.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
