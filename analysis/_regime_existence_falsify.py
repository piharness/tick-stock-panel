"""证伪「单边/震荡都是伪命题、一切都是震荡」。

三个层次的检验，互不依赖：

E1 本体论（不需要任何标签）：对数价格是否有可回归的中枢？
   ADF（不能拒绝单位根）+ KPSS（拒绝平稳）+ OU 半衰期 >> 样本长度
   ⇒ 不存在「震荡」所需的中心，因此「一切震荡」为假。

E2 结构（不需要标签）：VR(q) 剖面 + Kaufman 效率比 ER(K) vs 符号置换零分布。
   「一切震荡」预测 VR(q) 随 q 单调降到 0 附近、ER 低于零分布；
   「有方向持续性」预测相反。两者可同时部分成立 —— 这正是要报告的。

E3 认识论（生产口径的因果标签器）：ZigZag(θ) 带 confirmed_index 重放。
   全样本标签 vs 当日可知标签的偏差率 = 用户所指「未来函数」的量化。
   再测「确认之后」的前瞻收益是否仍然方向可辨（conditional vs conditional，
   非重叠取样 + 块 bootstrap），这是把「滞后」与「不存在」分开的那一刀。

数据：data/.scratch/analog/idx/*.parquet（sina，2002 起，日频收盘）。
不写生产数据，只落 .scratch。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "regime_falsify"
OUT.mkdir(parents=True, exist_ok=True)

SYMBOLS = ["000300.SH", "000001.SH", "000905.SH", "399006.SZ"]


# ── 基础统计（无 scipy，全部手写 OLS / 稳健方差） ─────────────────


def _ols(y: np.ndarray, X: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """返回 beta, se(HC1 近似用经典 se), resid。"""
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    n, k = X.shape
    s2 = float(resid @ resid) / (n - k)
    xtx_inv = np.linalg.inv(X.T @ X)
    se = np.sqrt(np.maximum(np.diag(xtx_inv) * s2, 0.0))
    return beta, se, resid


def adf_tstat(y: np.ndarray, lags: int = 5) -> float:
    """常数项 + lags 阶差分的 ADF，返回 y_{t-1} 系数的 t 值。"""
    dy = np.diff(y)
    n = len(dy)
    rows = n - lags
    Y = dy[lags:]
    cols = [np.ones(rows), y[lags:-1] if lags else y[:-1]] if False else None
    X = [np.ones(rows), y[lags : lags + rows]]
    for i in range(1, lags + 1):
        X.append(dy[lags - i : lags - i + rows])
    Xa = np.column_stack(X)
    beta, se, _ = _ols(Y, Xa)
    return float(beta[1] / se[1])


def kpss_stat(y: np.ndarray, nlags: int | None = None) -> float:
    """水平平稳性 KPSS（常数），Bartlett 核。原假设：平稳。"""
    n = len(y)
    e = y - y.mean()
    S = np.cumsum(e)
    eta = float((S @ S) / n**2)
    if nlags is None:
        nlags = int(np.floor(4 * (n / 100.0) ** 0.25))
    s2 = float(e @ e) / n
    for j in range(1, nlags + 1):
        w = 1.0 - j / (nlags + 1.0)
        s2 += 2.0 * w * float(e[j:] @ e[:-j]) / n
    return eta / s2 if s2 > 0 else float("nan")


def ou_half_life(y: np.ndarray) -> float:
    """Δy = a + b·y_{t-1}；b<0 时半衰期 = -ln2/ln(1+b) 天。"""
    dy = np.diff(y)
    X = np.column_stack([np.ones(len(dy)), y[:-1]])
    beta, _, _ = _ols(dy, X)
    b = float(beta[1])
    if b >= 0:
        return float("inf")
    return float(-np.log(2.0) / np.log(1.0 + b))


def variance_ratio(r: np.ndarray, q: int) -> tuple[float, float]:
    """Lo–MacKinlay 异方差稳健 VR 与 z。"""
    n = len(r)
    mu = r.mean()
    var1 = float(((r - mu) ** 2).sum()) / (n - 1)
    rc = np.concatenate([[0.0], np.cumsum(r)])
    rq = rc[q:] - rc[:-q]
    m = q * (n - q + 1) * (1.0 - q / n)
    varq = float(((rq - q * mu) ** 2).sum()) / m
    vr = varq / var1
    d = 0.0
    denom = float(((r - mu) ** 2).sum()) ** 2
    for j in range(1, q):
        num = float((((r[j:] - mu) ** 2) * ((r[:-j] - mu) ** 2)).sum())
        d += (2.0 * (q - j) / q) ** 2 * (num / denom)
    z = (vr - 1.0) / np.sqrt(d) if d > 0 else float("nan")
    return float(vr), float(z)


def efficiency_ratio(px: np.ndarray, k: int) -> float:
    """Kaufman ER：(净位移)/(路径长度)，K 日窗口的非重叠均值。"""
    d = np.abs(np.diff(px))
    n = len(d)
    net = np.abs(px[k:] - px[:-k])
    path = np.convolve(d, np.ones(k), mode="valid")[: n - k + 1]
    with np.errstate(divide="ignore", invalid="ignore"):
        er = net / path
    er = er[np.isfinite(er)]
    return float(np.mean(er)) if er.size else float("nan")


# ── 因果 ZigZag：pivot 带 confirmed_index ────────────────────────


def zigzag(px: np.ndarray, theta: float) -> list[dict]:
    """标准 ZigZag。返回 [{idx, kind, conf_idx}]，idx 是极值位置，conf_idx 是反向 θ 走完的那天。

    kind: 'L' 底 / 'H' 顶。最后一个 pivot 的 conf_idx=None（尚未确认）。
    """
    piv: list[dict] = []
    # 初始方向未定：先找第一个 θ 级行情
    anchor_i, anchor_p, direction = 0, px[0], 0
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
                piv.append({"idx": lo_i, "kind": "L", "conf_idx": i})
                hi_i, hi_p = i, p
            elif p <= hi_p * (1 - theta):
                direction = -1
                piv.append({"idx": hi_i, "kind": "H", "conf_idx": i})
                lo_i, lo_p = i, p
        elif direction == 1:
            if p <= hi_p * (1 - theta):
                piv.append({"idx": hi_i, "kind": "H", "conf_idx": i})
                direction = -1
                lo_i, lo_p = i, p
        else:
            if p >= lo_p * (1 + theta):
                piv.append({"idx": lo_i, "kind": "L", "conf_idx": i})
                direction = 1
                hi_i, hi_p = i, p
    # 收尾：最后一个极值未确认
    if direction == 1:
        if not piv or piv[-1]["kind"] != "H":
            piv.append({"idx": hi_i, "kind": "H", "conf_idx": None})
    else:
        if not piv or piv[-1]["kind"] != "L":
            piv.append({"idx": lo_i, "kind": "L", "conf_idx": None})
    return piv


def causal_labels(px: np.ndarray, theta: float) -> np.ndarray:
    """当日可知标签：只用到 t 为止的确认，不碰未来的极值。

    0 = 未定（在最后一个 pivot 的形成带 0.4θ 内，方向未确认）
    1 = 单边上升（最后一个已确认 pivot 是底，且已离开形成带）
   -1 = 单边下降
    """
    band = 0.4 * theta
    piv = zigzag(px, theta)
    lab = np.zeros(len(px), dtype=int)
    events = [(p["conf_idx"], p) for p in piv if p["conf_idx"] is not None]
    events.sort()
    cur_kind, cur_px, ei = None, None, 0
    last_conf = None
    for i in range(len(px)):
        while ei < len(events) and events[ei][0] == i:
            p = events[ei][1]
            cur_kind, cur_px, last_conf = p["kind"], px[p["idx"]], i
            ei += 1
        if cur_kind is None:
            lab[i] = 0
            continue
        p = px[i]
        if cur_kind == "L":
            lab[i] = 1 if p > cur_px * (1 + band) else (0 if p >= cur_px * (1 - band) else -1)
        else:
            lab[i] = -1 if p < cur_px * (1 - band) else (0 if p <= cur_px * (1 + band) else 1)
    return lab


def hindsight_labels(px: np.ndarray, theta: float) -> np.ndarray:
    """全样本标签：最后一条腿的方向（事后已知），这是用户抱怨的那个东西。"""
    piv = zigzag(px, theta)
    lab = np.zeros(len(px), dtype=int)
    stops = [p["idx"] for p in piv] + [len(px)]
    for k, p in enumerate(piv):
        a, b = stops[k], stops[k + 1]
        # 底→顶 记为上升腿；顶→底 记为下降腿
        lab[a:b] = 1 if p["kind"] == "L" else -1
    return lab


# ── 确认后的前瞻收益（非重叠 + 块 bootstrap） ──────────────────


def confirmed_entry_returns(px: np.ndarray, piv: list[dict], horizons=(20, 60, 120)):
    """在 pivot 被确认的当天入场，看之后 h 日的收益；同向事件间隔 < h 的丢弃以避免重叠。"""
    res = {}
    for h in horizons:
        for kind, name in (("L", "up"), ("H", "down")):
            days = [p["conf_idx"] for p in piv if p["kind"] == kind and p["conf_idx"] is not None]
            last = -10**9
            rets = []
            for d in days:
                if d - last < h:
                    continue
                if d + h < len(px):
                    rets.append(px[d + h] / px[d] - 1.0)
                    last = d
            res[f"{name}_{h}"] = np.array(rets) if rets else np.array([])
    return res


def block_bootstrap_ci(x: np.ndarray, block: int = 5, n_boot: int = 4000, seed: int = 7):
    if x.size < 3:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    n = len(x)
    nb = int(np.ceil(n / block))
    means = np.empty(n_boot)
    for b in range(n_boot):
        starts = rng.integers(0, max(n - block, 1), size=nb)
        idx = (starts[:, None] + np.arange(block)[None, :]).ravel()[:n]
        means[b] = x[idx].mean()
    return (float(np.quantile(means, 0.025)), float(np.quantile(means, 0.975)))


# ── 主流程 ──────────────────────────────────────────────────


def load(sym: str) -> pd.DataFrame:
    df = pd.read_parquet(IDX / f"{sym}.parquet")
    df["date"] = pd.to_datetime(df["date"])
    df = df.dropna(subset=["close"]).sort_values("date").reset_index(drop=True)
    df = df[df["close"] > 0]
    return df


def run(sym: str) -> dict:
    df = load(sym)
    px = df["close"].to_numpy(dtype=float)
    ly = np.log(px)
    r = np.diff(ly)
    out: dict = {"symbol": sym, "start": str(df["date"].iloc[0].date()),
                 "end": str(df["date"].iloc[-1].date()), "n": int(len(px))}

    out["adf_t"] = round(adf_tstat(ly, 5), 3)
    out["kpss"] = round(kpss_stat(ly), 4)
    out["ou_half_life_days"] = (round(ou_half_life(ly), 1)
                                if np.isfinite(ou_half_life(ly)) else None)

    vrs = {}
    for q in (2, 5, 10, 20, 60, 120, 250, 500):
        if len(r) > q * 4:
            vr, z = variance_ratio(r, q)
            vrs[str(q)] = {"vr": round(vr, 4), "z": round(z, 3)}
    out["vr"] = vrs

    # 符号置换零分布：保留 |r| 的路径（波动聚集原样保留），只打乱方向
    rng = np.random.default_rng(11)
    sign = np.sign(r)
    sign[sign == 0] = 1.0
    n_shuffle = 600
    er_real, er_null = {}, {}
    for k in (20, 60, 250):
        er_real[str(k)] = round(efficiency_ratio(px, k), 4)
        null = []
        for _ in range(n_shuffle):
            rs = np.abs(r) * rng.permutation(sign)
            pxs = px[0] * np.exp(np.concatenate([[0.0], np.cumsum(rs)]))
            null.append(efficiency_ratio(pxs, k))
        null = np.array(null)
        er_null[str(k)] = {"mean": round(float(null.mean()), 4),
                           "p95": round(float(np.quantile(null, 0.95)), 4),
                           "p_value_ge": round(float((null >= er_real[str(k)]).mean()), 4)}
    out["er"] = {"real": er_real, "null": er_null}

    # 因果 vs 全样本标签
    theta = 0.20
    piv = zigzag(px, theta)
    lab_causal = causal_labels(px, theta)
    lab_hind = hindsight_labels(px, theta)
    n = len(px)
    out["zigzag"] = {
        "theta": theta,
        "pivots": len(piv),
        "confirmed": sum(1 for p in piv if p["conf_idx"] is not None),
        "lag_median_days": round(float(np.median([p["conf_idx"] - p["idx"] for p in piv
                                                  if p["conf_idx"] is not None])), 1),
    }
    out["label_share_causal"] = {
        "up": round(float((lab_causal == 1).mean()), 4),
        "down": round(float((lab_causal == -1).mean()), 4),
        "undecided": round(float((lab_causal == 0).mean()), 4),
    }
    out["label_share_hindsight"] = {
        "up": round(float((lab_hind == 1).mean()), 4),
        "down": round(float((lab_hind == -1).mean()), 4),
    }
    out["revision_rate"] = round(float((lab_causal != lab_hind).mean()), 4)
    # 事后是单边、当时却只能说「未定」的比例（这就是用户说的未来函数）
    out["up_but_undecided"] = round(float(((lab_hind == 1) & (lab_causal == 0)).mean() / max((lab_hind == 1).mean(), 1e-9)), 4)
    # 事后升、当时却判成降（真正的反向错判）
    out["up_but_down"] = round(float(((lab_hind == 1) & (lab_causal == -1)).mean() / max((lab_hind == 1).mean(), 1e-9)), 4)

    # 确认后前瞻收益
    ents = confirmed_entry_returns(px, piv)
    tbl = {}
    for k, v in ents.items():
        if v.size == 0:
            continue
        lo, hi = block_bootstrap_ci(v)
        tbl[k] = {"n": int(v.size), "mean": round(float(v.mean()) * 100, 3),
                  "median": round(float(np.median(v)) * 100, 3),
                  "ci95": [round(lo * 100, 3), round(hi * 100, 3)]}
    out["after_confirm"] = tbl
    return out


def main() -> None:
    results = {}
    for s in SYMBOLS:
        try:
            results[s] = run(s)
            print(f"[ok] {s}")
        except Exception as e:  # noqa: BLE001
            results[s] = {"error": repr(e)}
            print(f"[err] {s}: {e}")

    # 跨标的汇总：ER 超额（real - null mean）与 VR 长端
    summary = {}
    for s, r in results.items():
        if "er" not in r:
            continue
        summary[s] = {
            "er_excess": {k: round(r["er"]["real"][k] - r["er"]["null"][k]["mean"], 4) for k in ("20", "60", "250")},
            "vr_250": r["vr"].get("250", {}).get("vr"),
            "vr_500": r["vr"].get("500", {}).get("vr"),
            "hl": r["ou_half_life_days"],
        }
    payload = {"results": results, "summary": summary}
    (OUT / "falsify.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                      encoding="utf-8")

    print("\n=== 汇总 ===")
    for s, v in summary.items():
        print(s, v)
    print("\n=== 详细（000300.SH）===")
    print(json.dumps(results.get("000300.SH", {}), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
