"""配对格 Step 0：相对位移的前提检验（P1 半衰期 / P2 条件回归 / P3 算术负控）。

只回答一个问题：把格从「绝对价格」搬到「相对同行业的位移」之后，
被交易的那个东西是不是**比价格更会回归**？

如果不，整个 B 路作废，不必建网格引擎——这是本脚本存在的唯一理由。

三条判据（跑之前写死，见 docs/structural-edge/etf-pair-grid-step0.md）：
  P1  zn（相对位移去趋势）的 AR(1) 半衰期 ≤ lpn（绝对价格去趋势）的 1/3，且 ≤ 40 日
  P2  |zn| > 1.5 之后 20 日的条件回归 > 0，且近似 t > 2
  P3  含自身基准（include_self）的回归幅度不得高于留一法 2 倍；否则 edge 是自身权重的算术产物

口径：全部复用 `_diag_industry_etf_asym`（close_adj / _dejump / classify），
本文件不复制任何价格或分类公式。

用法：
    backend/.venv/Scripts/python.exe analysis/_diag_etf_pair_grid.py --step 0
    backend/.venv/Scripts/python.exe analysis/_diag_etf_pair_grid.py --step 0 --min-amt 5e7
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _diag_industry_etf_asym as core  # noqa: E402  （口径唯一产地，故意不复制）

BACKFILL = ROOT / "data/backfill_20261204/etf_daily_full.parquet"
OUT_JSON = ROOT / "analysis/_diag_etf_pair_grid_step0.json"
OUT_JSON1 = ROOT / "analysis/_diag_etf_pair_grid_step1.json"
OUT_JSON2 = ROOT / "analysis/_diag_etf_pair_grid_step2.json"
PANEL_DIR = ROOT / "data/_diag_pair_grid"

WIN, MINP = 250, 200       # 去趋势窗口：与 dd52/pos250 同口径
THR = 1.5                  # 事件阈值（σ）
HORIZONS = (5, 10, 20)


# ---------------------------------------------------------------- 面板
def load_panel(min_amt: float) -> pd.DataFrame:
    raw = pd.read_parquet(BACKFILL)
    d, _ = core.load(etf_raw=raw)
    d = d[d["close_adj"].notna() & (d["close_adj"] > 0)].copy()
    if min_amt > 0:
        d = d[d["amt20"].fillna(0.0) >= min_amt]
    return d


def add_series(d: pd.DataFrame, include_self: bool) -> pd.DataFrame:
    """自身腿 + 行业基准腿（留一法或含自身）+ 两条价格序列。"""
    x = d.copy()
    r = x["ret"].astype(float)
    w = x["amount"].astype(float).where(r.notna(), 0.0).fillna(0.0)
    wr = w * r.fillna(0.0)
    key = [x["industry"], x["date"]]
    x["S"] = wr.groupby(key).transform("sum")
    x["W"] = w.groupby(key).transform("sum")
    if include_self:
        den = x["W"].where(x["W"] > 0)
        x["exret"] = x["S"] / den
    else:
        den = (x["W"] - w).where((x["W"] - w) > 0)
        x["exret"] = (x["S"] - wr) / den
    x = x.sort_values(["symbol", "date"])
    x["bench"] = x.groupby("symbol")["exret"].transform(
        lambda s: (1.0 + s.fillna(0.0)).cumprod()
    )
    x["z"] = np.log(x["close_adj"]) - np.log(x["bench"])
    x["lp"] = np.log(x["close_adj"])
    # 事件当日的同行数量（配对稳健性）
    npeer = x.groupby(["industry", "date"])["symbol"].transform("nunique") - 1
    x["n_peer"] = npeer
    return x


def detrend(x: pd.DataFrame) -> pd.DataFrame:
    """去趋势 + 标准化：z 用 rolling 250 中位数作锚（不用均线，避免被趋势拖走）。

    `*sd` 必须留档：事件研究的分母要用**事件当日**的 sd，不能用 h 日后的 sd。
    取后者的 sd 会随波动率均值回归而缩小，凭空造出正回归（已踩）。
    """
    out = x
    for col, tag in (("z", "z"), ("lp", "lp")):
        gb = x.groupby("symbol")[col]
        med = gb.transform(lambda s: s.rolling(WIN, min_periods=MINP).median())
        sd = gb.transform(lambda s: s.rolling(WIN, min_periods=MINP).std())
        out[f"{tag}d"] = x[col] - med
        out[f"{tag}sd"] = sd
        out[f"{tag}n"] = out[f"{tag}d"] / sd.where(sd > 0)
    return out


# ---------------------------------------------------------------- 统计
def half_life(rho: float) -> float:
    if not (0.0 < rho < 1.0):
        return float("inf")
    return float(np.log(0.5) / np.log(rho))


def ar1(x: pd.DataFrame, col: str) -> dict:
    """符号内去均值的合并 AR(1)。

    Δz = a + φ·z_{t-1}  ⇒  ρ = 1 + φ。**半衰期要用 ρ 算，不是 φ**——φ≈0 不是"不相关"，
    而是 ρ≈1（随机游走），写 half_life(φ) 会得到 inf 的错读数（已踩）。
    """
    y = x[["symbol", "date", col]].dropna().copy()
    y["lag"] = y.groupby("symbol")[col].shift(1)
    y["d"] = y[col] - y["lag"]
    y = y.dropna()
    y["ll"] = y["lag"] - y.groupby("symbol")["lag"].transform("mean")
    y["dd"] = y["d"] - y.groupby("symbol")["d"].transform("mean")
    den = float((y["ll"] ** 2).sum())
    phi = float((y["ll"] * y["dd"]).sum() / den) if den > 0 else float("nan")

    per = []
    for _, g in y.groupby("symbol"):
        if len(g) < 250:
            continue
        l = g["lag"] - g["lag"].mean()
        dd = g["d"] - g["d"].mean()
        den_i = float((l * l).sum())
        if den_i > 0:
            per.append(float((l * dd).sum() / den_i))
    per_arr = np.asarray(per)
    med = float(np.median(per_arr)) if per_arr.size else float("nan")
    return {
        "phi_pooled": round(phi, 5),
        "rho_pooled": round(1.0 + phi, 5),
        "half_life_pooled": round(half_life(1.0 + phi), 2),
        "rho_median": round(1.0 + med, 5),
        "half_life_median": round(half_life(1.0 + med), 2),
        "n_symbols": int(per_arr.size),
        "n_obs": int(len(y)),
    }


def event_reversion(x: pd.DataFrame, col: str, detr_col: str, scale_col: str,
                    truth_col: str, thr: float = THR) -> dict:
    """|col| > thr 的首日入场，看 h 日后的回归。

    **`truth_col` 才是判据，`detr_col` 只作对照。**
    上一版把 `zd = z − rolling_median` 的变化当回归，多算了 67bp：中位数锚在 20 日里向价格
    靠拢，价格一动不动也能让 zd 回到 0。踩过一次，写死在这里：**事件可以用滞后的锚来定义，
    收益必须用原始价格量。**

      rev_bp       —— truth_col 的原始变化（bp），判据与量级都用这个
      rev_bp_detr  —— detr_col 的变化，只用来暴露锚漂移有多大
      rev_sigma    —— truth 变化 / **事件当日** sd（分母不能取 h 日后的 sd）
    """
    rows = []
    for sym, g in x.groupby("symbol"):
        g = g.dropna(subset=[col, truth_col, detr_col, scale_col])
        s = g[col].to_numpy(float)
        if len(s) < MINP + max(HORIZONS) + 1:
            continue
        tr = g[truth_col].to_numpy(float)
        de = g[detr_col].to_numpy(float)
        sc = g[scale_col].to_numpy(float)
        dates = g["date"].to_numpy()
        npeer = g["n_peer"].to_numpy()
        for mask, sign in ((s < -thr, +1.0), (s > thr, -1.0)):
            entry = mask & ~np.concatenate(([False], mask[:-1]))
            for i in np.flatnonzero(entry):
                if sc[i] <= 0:
                    continue
                for h in HORIZONS:
                    if i + h >= len(s):
                        continue
                    d_tr = sign * (tr[i + h] - tr[i])
                    d_de = sign * (de[i + h] - de[i])
                    rows.append((dates[i], sym, int(sign), h, d_tr * 1e4, d_de * 1e4,
                                 d_tr / sc[i], int(npeer[i]), float(s[i + h])))
    ev = pd.DataFrame(rows, columns=["date", "symbol", "sign", "h", "rev_bp", "rev_bp_detr",
                                     "rev_sigma", "n_peer", "s_after"])
    out: dict = {"n_events": int(len(ev))}
    for h in HORIZONS:
        e = ev[ev["h"] == h]
        if e.empty:
            continue
        daily = e.groupby("date")["rev_bp"].mean()
        t = float(daily.mean() / (daily.std(ddof=1) / np.sqrt(max(len(daily) / h, 1.0)))) \
            if len(daily) > 2 and daily.std(ddof=1) > 0 else float("nan")
        keep = []
        for _, g in e.sort_values(["symbol", "date"]).groupby("symbol"):
            last = None
            for row in g.itertuples(index=False):
                if last is None or (row.date - last).days >= h * 1.4:
                    keep.append(row)
                    last = row.date
        k = pd.DataFrame(keep, columns=e.columns) if keep else e.iloc[0:0]
        kd = k.groupby("date")["rev_bp"].mean()
        kt = float(kd.mean() / (kd.std(ddof=1) / np.sqrt(len(kd)))) \
            if len(kd) > 2 and kd.std(ddof=1) > 0 else float("nan")
        out[f"h{h}"] = {
            "rev_bp": round(float(e["rev_bp"].mean()), 1),
            "rev_bp_detr": round(float(e["rev_bp_detr"].mean()), 1),
            "rev_bp_median": round(float(e["rev_bp"].median()), 1),
            "rev_sigma": round(float(e["rev_sigma"].mean()), 4),
            "t_approx": round(t, 2),
            "n_events": int(len(e)),
            "rev_bp_clean": round(float(k["rev_bp"].mean()), 1) if len(k) else None,
            "t_clean": round(kt, 2) if len(k) else None,
            "n_clean": int(len(k)),
            "rev_bp_low": round(float(e[e["sign"] > 0]["rev_bp"].mean()), 1),
            "rev_bp_high": round(float(e[e["sign"] < 0]["rev_bp"].mean()), 1),
            "persist_rate": round(float((e["s_after"].abs() >= thr).mean()), 3),
        }
        if h == max(HORIZONS):
            yr = e.groupby(e["date"].dt.year)["rev_bp"].agg(["mean", "size"])
            out[f"h{h}"]["by_year"] = {
                int(y): {"rev_bp": round(float(r["mean"]), 1), "n": int(r["size"])}
                for y, r in yr.iterrows()
            }
    return out


def by_peer_bucket(x: pd.DataFrame, col: str, raw_col: str, scale_col: str, h: int = 20) -> list[dict]:
    """按同行数量分档：2 只行业的基准噪声最大，机械回归也最强。"""
    rows = []
    for sym, g in x.groupby("symbol"):
        g = g.dropna(subset=[col, raw_col, scale_col])
        s = g[col].to_numpy(float)
        if len(s) < MINP + h + 1:
            continue
        zr = g[raw_col].to_numpy(float)
        sc = g[scale_col].to_numpy(float)
        npeer = g["n_peer"].to_numpy()
        for mask, sign in ((s < -THR, +1.0), (s > THR, -1.0)):
            entry = mask & ~np.concatenate(([False], mask[:-1]))
            for i in np.flatnonzero(entry):
                if i + h < len(s) and sc[i] > 0:
                    rows.append((int(npeer[i]), sign * (zr[i + h] - zr[i]) * 1e4))
    df = pd.DataFrame(rows, columns=["n_peer", "rev_bp"])
    if df.empty:
        return []
    df["bucket"] = pd.cut(df["n_peer"], [-1, 1, 4, 9, 999], labels=["1", "2-4", "5-9", "10+"])
    out = []
    for b, g in df.groupby("bucket", observed=True):
        out.append({"peers": str(b), "n": int(len(g)), "rev_bp": round(float(g["rev_bp"].mean()), 1)})
    return out


# ---------------------------------------------------------------- Step 1 引擎
# 设计依据 Step 0（docs/structural-edge/etf-pair-grid-step0.md）：
#   均匀格被否决（半衰期 80 日，交易周期内不穿越）⇒ 只做尾部触发
#   两侧不对称（高抛 +82bp / 低吸 +45bp）⇒ 高抛侧权重不打折
#   持续率 46% ⇒ 20 日时间盒强制到期，不做止损
THR2 = 2.5                 # 第二档：|z| ≥ 2.5σ 再加一格
HOLD = 20                  # 时间盒（交易日）
COST_RT_BP = 6.0           # 单腿往返（ETF：双边佣金 + 滑点，core.stats 默认同量级）
COST_RT_BP_2LEG = 12.0     # 双腿往返


def _entries(zn: np.ndarray, thr1: float = THR, thr2: float = THR2) -> list[tuple[int, float]]:
    """穿越段首（fresh crossing）才入场：回来再出去一次才算新事件。

    这是本仓已有的「段首唯一」纪律（`etf_watch.seg_first_today`），不是新发明。
    """
    out: list[tuple[int, float]] = []
    for i in range(1, len(zn)):
        a, b = zn[i - 1], zn[i]
        if np.isnan(a) or np.isnan(b):
            continue
        if a > -thr1 and b <= -thr1:
            out.append((i, +0.5))
        if a > -thr2 and b <= -thr2:
            out.append((i, +0.5))
        if a < thr1 and b >= thr1:
            out.append((i, -0.5))
        if a < thr2 and b >= thr2:
            out.append((i, -0.5))
    return out


def _run(zn: np.ndarray, r: np.ndarray, be: np.ndarray, entries: list[tuple[int, float]],
         cost_bp: float, hold: int, two_leg: bool) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = len(zn)
    w = np.zeros(n)
    cost = np.zeros(n)
    for i, wt in entries:
        end = min(i + hold, n - 1)
        w[i:end] += wt
        cost[i] += cost_bp / 1e4 * abs(wt)      # 往返成本一次记账，不分进出两笔
    pnl = np.zeros(n)
    # 信号 T 日收盘 → T+1 收盘建仓 → 从 T+1→T+2 起计收益（比开盘成交保守一天）
    if two_leg:
        pnl[2:] = w[:-2] * (r[2:] - be[2:])
    else:
        pnl[2:] = w[:-2] * r[2:]
    return w, cost, pnl - cost


def run_arm(x: pd.DataFrame, sig: str, two_leg: bool, cost_bp: float,
            label: str, random_ctrl: bool = False, seed: int = 7,
            side: str = "both") -> dict:
    """side: both / high（只做相对偏贵后的减仓）/ low（只做相对便宜后的加仓）。"""
    rng = np.random.default_rng(seed)
    frames, tranches = [], []
    n_sym = int(x["symbol"].nunique())
    for _, g in x.groupby("symbol", sort=False):
        g = g.dropna(subset=[sig, "ret", "exret"])
        if len(g) < MINP + HOLD + 5:
            continue
        zn = g[sig].to_numpy(float)
        r = g["ret"].to_numpy(float)
        be = g["exret"].to_numpy(float)
        dates = g["date"].to_numpy()
        real = _entries(zn)
        if side == "high":
            real = [t for t in real if t[1] < 0]
        elif side == "low":
            real = [t for t in real if t[1] > 0]
        if random_ctrl:
            k = len(real)
            hi = len(zn) - HOLD - 3
            if k == 0 or hi <= MINP:
                continue
            idx = rng.integers(MINP, hi, size=k)
            sgn = -0.5 if side == "high" else (0.5 if side == "low" else None)
            entries = [(int(i), float(sgn) if sgn else float(rng.choice([-0.5, 0.5]))) for i in idx]
        else:
            entries = real
        if not entries:
            continue
        w, cost, net = _run(zn, r, be, entries, cost_bp, HOLD, two_leg)
        frames.append(pd.DataFrame({"date": dates, "pnl": net, "w": w}))
        for i, wt in entries:
            e = min(i + HOLD, len(zn) - 1)
            tranches.append((wt, bool(abs(zn[e]) >= THR) if not np.isnan(zn[e]) else None))

    raw = pd.concat(frames, ignore_index=True)
    # 每只 ETF 固定占机动仓 1/N（N = 全宇宙只数）。用 sum/N 而不是当日可得只数取均值：
    # 后者会让 2015 年那 40 只票在时间序列里被放大到和 700 只同等权重（已踩）。
    d = raw.groupby("date")[["pnl", "w"]].sum() / n_sym
    eq = d["pnl"].cumsum()
    ann = float(d["pnl"].mean() * 252)
    vol = float(d["pnl"].std() * np.sqrt(252))
    expo = float(raw["w"].abs().sum())
    net_total = float(raw["pnl"].sum())
    yr = d.groupby(d.index.year)["pnl"].sum()
    return {
        "label": label,
        "n_tranches": len(tranches),
        "n_symbols": len(frames),
        "mean_abs_w": round(float(np.mean([abs(t[0]) for t in tranches])), 3) if tranches else None,
        "persist_rate": round(float(np.mean([t[1] for t in tranches if t[1] is not None])), 3)
        if tranches else None,
        "cum_net": round(float(eq.iloc[-1]), 4),
        "ann_net": round(ann, 4),
        "ann_vol": round(vol, 4),
        "sharpe": round(ann / vol, 2) if vol > 0 else None,
        "mdd": round(float((eq - eq.cummax()).min()), 4),
        "exposure_days": round(expo, 1),
        "net_bp_per_expo_day": round(net_total / expo * 1e4, 1) if expo > 0 else None,
        "by_year": {int(y): round(float(v) * 1e4, 0) for y, v in yr.items()},
        "pos_years": f"{int((yr > 0).sum())}/{len(yr)}",
    }


def step1(min_amt: float) -> dict:
    d = load_panel(min_amt)
    loo = detrend(add_series(d, include_self=False))
    inc = detrend(add_series(d, include_self=True))

    arms = {
        "A_abs_tail_1leg": run_arm(loo, "lpn", False, COST_RT_BP, "绝对尾部 单腿（两侧）"),
        "B1_rel_tail_1leg": run_arm(loo, "zn", False, COST_RT_BP, "相对尾部 单腿（两侧）"),
        "B2_rel_tail_2leg": run_arm(loo, "zn", True, COST_RT_BP_2LEG, "相对尾部 双腿（两侧）"),
        "B1_high_1leg": run_arm(loo, "zn", False, COST_RT_BP, "相对高抛 单腿（只减仓）", side="high"),
        "B2_high_2leg": run_arm(loo, "zn", True, COST_RT_BP_2LEG, "相对高抛 双腿", side="high"),
        "B1_low_1leg": run_arm(loo, "zn", False, COST_RT_BP, "相对低吸 单腿（只加仓）", side="low"),
        "B2_low_2leg": run_arm(loo, "zn", True, COST_RT_BP_2LEG, "相对低吸 双腿", side="low"),
        "C_random_high_2leg": run_arm(loo, "zn", True, COST_RT_BP_2LEG, "随机减仓 双腿（零信号）",
                                      random_ctrl=True, side="high"),
        "D_incl_self_2leg": run_arm(inc, "zn", True, COST_RT_BP_2LEG, "相对高抛 含自身（负控）", side="high"),
        "B2_high_cost20": run_arm(loo, "zn", True, 20.0, "相对高抛 双腿 成本20bp", side="high"),
    }
    out = {"meta": {"min_amt20": min_amt, "hold": HOLD, "thr1": THR, "thr2": THR2,
                    "cost_1leg_bp": COST_RT_BP, "cost_2leg_bp": COST_RT_BP_2LEG},
           "arms": arms}
    return out


# ---------------------------------------------------------------- Step 2 波动定格
# A 路：格宽 Δ = k·σ，而不是固定 2%。
# 硬约束（从 Step 0/1 学到的）：**Δ 在 episode 开始时冻结**。
# 若每天按当日 σ 重算档位，σ 一缩小档位就压到现价上方，价格不动也会成交——
# 那是重锚漂移的另一个版本（Step 0 的 67bp 教训）。
LADDER = 5          # 上下各 5 档，共 11 条价位；每档 1/10 资金，起点半仓
TRANCHE = 0.1
EP_MAX = 250        # episode 最长 250 交易日，到期强制平仓重开


def _grid_episode(px, sig, mode: str, k: float, cost_bp: float,
                  band_mult: float | None = None,
                  ep_max: int = EP_MAX) -> tuple[np.ndarray, list[dict]]:
    """单只 ETF 的连续网格：episode 内档位静态，越界或到期即结束并重开。

    仓位是「档位阶梯」：价格跌破下一档 ⇒ 加一格；涨回下一档 ⇒ 减一格。
    起点半仓，档数 L 与格宽 d 的关系决定箱体宽度 L·d。

    `band_mult` 不为空时，箱体宽度按**episode 自身波动尺度**定：
        L·d = band_mult · σ · √ep_max
    这是 A 路真正的着力点——±10% 这种圆整数字，对 σ=1.5% 的 ETF 只有 1.1 个
    horizon-σ，必然 93% 击穿（已实测）。
    """
    n = len(px)
    val = np.full(n, 1.0)
    cash, shares = 1.0, 0.0
    eps: list[dict] = []
    i = 0
    cur_j = 0
    base = np.nan
    d = np.nan
    L = LADDER
    tr = TRANCHE
    ep_start = 0
    ep_v0 = 1.0
    open_ep = False

    while i < n:
        p = px[i]
        if not np.isfinite(p) or p <= 0:
            val[i] = cash + shares * (p if np.isfinite(p) else 0.0)
            i += 1
            continue

        if not open_ep:
            s = sig[i]
            if not np.isfinite(s) or s <= 0:
                val[i] = cash + shares * p
                i += 1
                continue
            base = p
            d = k * s if mode == "vol" else k
            if not np.isfinite(d) or d <= 0.0005:
                val[i] = cash + shares * p
                i += 1
                continue
            if band_mult is None:
                L, tr = LADDER, TRANCHE
            else:
                L = int(max(3, min(40, round(band_mult * s * np.sqrt(ep_max) / d))))
                tr = 0.5 / L
            cur_j = 0
            # 换 episode 时**保住净值**：把当前权益重新配成半仓，不能重置回 1.0
            # （重置会直接丢掉复利，把累计收益变成 episode 数的函数——已踩）
            v_now = cash + shares * p
            shares, cash = 0.5 * v_now / base, 0.5 * v_now
            ep_start = i
            ep_v0 = v_now
            open_ep = True
            val[i] = cash + shares * p
            i += 1
            continue

        # 只用收盘价判档位，**不用 hi/lo**：一根 bar 内的先高后低还是先低后高无法确定，
        # 同时用两个极值会让「加了几档又卖了几档」和 cur_j 对不上，仓位与现金直接漂移
        # （已踩：净值跑成负数）。代价是把日内往返全让掉，属于保守口径。
        j_new = cur_j
        while j_new > -L and p <= base * np.exp((j_new - 1) * d):
            j_new -= 1
        while j_new < L and p >= base * np.exp((j_new + 1) * d):
            j_new += 1

        for j in range(cur_j - 1, j_new - 1, -1):        # 向下逐档买入
            price = base * np.exp(j * d)
            shares += tr / price
            cash -= tr
            cash -= cost_bp / 2e4 * tr
        for j in range(cur_j + 1, j_new + 1):            # 向上逐档卖出
            price = base * np.exp(j * d)
            shares -= tr / price
            cash += tr
            cash -= cost_bp / 2e4 * tr
        cur_j = j_new

        val[i] = cash + shares * p

        breach = cur_j <= -L or cur_j >= L
        timeout = (i - ep_start) >= ep_max
        if breach or timeout:
            # 超额必须**按 episode 内归一**：val 是跨 episode 累计的净值，static 是当期重定基的，
            # 直接相减会把历史盈亏带进来（已踩：单笔超额跑到 −39%）。
            static = 0.5 * (p / base) + 0.5      # 同期「半仓死拿」，起点 = 1.0
            grid_r = float(val[i] / ep_v0)       # 本期网格净值，起点 = 1.0
            eps.append({
                "base_i": ep_start, "end_i": i, "days": i - ep_start,
                "breach": bool(breach), "breach_dir": int(np.sign(cur_j)) if breach else 0,
                "grid_val": round(grid_r, 6), "static_val": round(float(static), 6),
                "excess": float(grid_r - static), "base": float(base), "d": float(d),
                "L": int(L),
            })
            open_ep = False
        i += 1

    if open_ep:
        p = px[n - 1]
        static = 0.5 * (p / base) + 0.5
        grid_r = float((cash + shares * p) / ep_v0)
        eps.append({"base_i": ep_start, "end_i": n - 1, "days": n - 1 - ep_start,
                    "breach": False, "breach_dir": 0, "grid_val": round(grid_r, 6),
                    "static_val": round(float(static), 6), "excess": float(grid_r - static),
                    "base": float(base), "d": float(d), "L": int(L)})
    return val, eps


def run_grid(x: pd.DataFrame, mode: str, k: float, label: str, cost_bp: float = COST_RT_BP,
             permute: bool = False, seed: int = 11, band_mult: float | None = None) -> dict:
    rng = np.random.default_rng(seed)
    vals, eps_all = {}, []
    for _, g in x.groupby("symbol", sort=False):
        g = g.dropna(subset=["close_adj", "vol20"])
        if len(g) < MINP + 30:
            continue
        px = g["close_adj"].to_numpy(float)
        sig = g["vol20"].to_numpy(float)
        if permute:
            ok = np.isfinite(sig)
            perm = sig.copy()
            perm[ok] = rng.permutation(sig[ok])
            sig = perm
        val, eps = _grid_episode(px, sig, mode, k, cost_bp, band_mult)
        vals[g["symbol"].iloc[0]] = (g["date"].to_numpy(), val)
        vp = x[x["symbol"] == g["symbol"].iloc[0]]["volpct"].to_numpy(float)
        for e in eps:
            e["volpct"] = float(vp[e["base_i"]]) if e["base_i"] < len(vp) else np.nan
            e["symbol"] = g["symbol"].iloc[0]
        eps_all.extend(eps)

    n_sym = int(x["symbol"].nunique())
    frames = [pd.DataFrame({"date": dt, "symbol": sym, "val": v})
              for sym, (dt, v) in vals.items()]
    raw = pd.concat(frames, ignore_index=True)
    # 未上市/无数据的日子按「现金 1.0」处理，再取横截面等权。
    # 不能用 sum/当日只数：2015 年只有 40 只票，会被放大到与 700 只同等权重（已踩两次）。
    piv = raw.pivot_table(index="date", columns="symbol", values="val")
    d = piv.fillna(1.0).mean(axis=1).sort_index()
    ret = d.pct_change().fillna(0.0)
    eq = d
    ann = float(eq.iloc[-1] ** (252 / max(len(eq), 1)) - 1) if eq.iloc[-1] > 0 else float("nan")
    vol = float(ret.std() * np.sqrt(252))
    mdd = float((eq / eq.cummax() - 1).min())

    ep = pd.DataFrame(eps_all)
    slope, slope_t = (None, None)
    if len(ep) > 100 and ep["volpct"].notna().sum() > 100:
        e2 = ep.dropna(subset=["volpct"]).copy()
        e2["xp"] = e2["volpct"] - e2["volpct"].mean()
        b = float((e2["xp"] * e2["excess"]).sum() / (e2["xp"] ** 2).sum())
        resid = e2["excess"] - e2["xp"] * b
        se = float(np.sqrt((resid ** 2).sum() / (len(e2) - 2) / (e2["xp"] ** 2).sum()))
        slope, slope_t = b * 1e4, b / se

    return {
        "label": label,
        "n_episodes": int(len(ep)),
        "breach_rate": round(float(ep["breach"].mean()), 3) if len(ep) else None,
        "mean_days": round(float(ep["days"].mean()), 1) if len(ep) else None,
        "mean_delta_pct": round(float(ep["d"].mean()) * 100, 2) if len(ep) else None,
        "cum": round(float(eq.iloc[-1] - 1), 4),
        "ann": round(ann, 4),
        "ann_vol": round(vol, 4),
        "mdd": round(mdd, 4),
        "excess_sum": round(float(ep["excess"].sum()) / n_sym, 4) if len(ep) else None,
        "excess_bp_per_ep": round(float(ep["excess"].mean()) * 1e4, 1) if len(ep) else None,
        "vol_slope_bp": round(slope, 1) if slope is not None else None,
        "vol_slope_t": round(slope_t, 2) if slope_t is not None else None,
    }


def step2(min_amt: float) -> dict:
    d = load_panel(min_amt)
    x = add_series(d, include_self=False)
    x = detrend(x)
    x["volpct"] = x.groupby("date")["vol20"].rank(pct=True)
    med_sig = float(x.loc[x["vol20"] > 0, "vol20"].median())
    k2 = 0.02 / med_sig          # 使 V 臂的中位格宽 = 2%，与 F 臂同一把尺
    arms = {
        "F_fix": run_grid(x, "fix", 0.020, "固定 Δ2% / 箱体±10%"),
        "V_d": run_grid(x, "vol", k2, "只定格宽（Δ=kσ，箱体±5Δ）"),
        "V_band": run_grid(x, "fix", 0.020, "只定箱体（箱体=2σ√T，Δ2%）", band_mult=2.0),
        "V_both": run_grid(x, "vol", k2, "格宽+箱体都定（Δ=kσ，箱体=2σ√T）", band_mult=2.0),
        "V_both_k15": run_grid(x, "vol", k2 * 1.5, "双定 k×1.5", band_mult=2.0),
        "V_both_b3": run_grid(x, "vol", k2, "双定 箱体=3σ√T", band_mult=3.0),
        "V_perm": run_grid(x, "vol", k2, "双定 置换σ（零信号）", band_mult=2.0, permute=True),
    }
    return {"meta": {"min_amt20": min_amt, "ladder": LADDER, "ep_max": EP_MAX,
                     "median_sigma20": round(med_sig, 5), "k_for_2pct": round(k2, 3),
                     "cost_rt_bp": COST_RT_BP}, "arms": arms}


# ---------------------------------------------------------------- 主流程
def step0(min_amt: float) -> dict:
    d = load_panel(min_amt)
    print(f"[data] rows={len(d):,} symbols={d['symbol'].nunique()} "
          f"industries={d['industry'].nunique()} "
          f"range={d['date'].min().date()}..{d['date'].max().date()}")

    res: dict = {
        "meta": {
            "backfill": str(BACKFILL.relative_to(ROOT)),
            "min_amt20": min_amt,
            "rows": int(len(d)),
            "symbols": int(d["symbol"].nunique()),
            "industries": int(d["industry"].nunique()),
            "date_min": str(d["date"].min().date()),
            "date_max": str(d["date"].max().date()),
            "window": WIN,
            "thr_sigma": THR,
        }
    }

    loo = detrend(add_series(d, include_self=False))
    inc = detrend(add_series(d, include_self=True))

    res["P1_ar1"] = {
        "relative_loo": ar1(loo, "z"),
        "relative_detrended": ar1(loo, "zd"),
        "absolute_price": ar1(loo, "lp"),
    }
    res["P2_events"] = {
        "relative_loo": event_reversion(loo, "zn", "zd", "zsd", truth_col="z"),
        "absolute_price": event_reversion(loo, "lpn", "lpd", "lpsd", truth_col="lp"),
        "relative_incl_self": event_reversion(inc, "zn", "zd", "zsd", truth_col="z"),
    }
    res["peer_buckets"] = by_peer_bucket(loo, "zn", "z", "zsd", h=20)
    res["meta"]["z_sd_bp_median"] = round(float(loo["zsd"].median()) * 1e4, 1)
    res["meta"]["lp_sd_bp_median"] = round(float(loo["lpsd"].median()) * 1e4, 1)

    # P3：含自身 / 留一 的回归幅度比
    try:
        r_loo = res["P2_events"]["relative_loo"]["h20"]["rev_bp"]
        r_inc = res["P2_events"]["relative_incl_self"]["h20"]["rev_bp"]
        res["P3_ratio_incl_over_loo"] = round(float(r_inc / r_loo), 3) if r_loo else None
    except KeyError:
        res["P3_ratio_incl_over_loo"] = None

    # 中间面板留档（便于复查，不进 git 大文件）
    PANEL_DIR.mkdir(parents=True, exist_ok=True)
    cols = ["symbol", "date", "industry", "close_adj", "z", "zd", "zn", "n_peer", "amt20"]
    loo[cols].to_parquet(PANEL_DIR / "panel_loo.parquet", index=False)

    OUT_JSON.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    return res


def render(res: dict) -> None:
    m = res["meta"]
    print(f"\n面板：{m['symbols']} 只 / {m['industries']} 行业 / {m['rows']:,} 行 / "
          f"{m['date_min']}..{m['date_max']}")

    print("\nP1  AR(1) 与半衰期（符号内去均值，ρ = 1 + φ）")
    print(f"{'序列':<24}{'rho':>9}{'HL(pooled)':>12}{'rho(median)':>13}{'HL(median)':>12}")
    names = {"relative_loo": "相对位移 原始 z", "relative_detrended": "相对位移 去趋势 zd",
             "absolute_price": "绝对价格（对照）"}
    for k, label in names.items():
        r = res["P1_ar1"][k]
        print(f"{label:<24}{r['rho_pooled']:>9.4f}{r['half_life_pooled']:>12.1f}"
              f"{r['rho_median']:>13.4f}{r['half_life_median']:>12.1f}")

    print(f"\n波动尺度：1σ(z) = {res['meta']['z_sd_bp_median']}bp，"
          f"1σ(绝对价) = {res['meta']['lp_sd_bp_median']}bp")

    print("\nP2  |z|>1.5 之后的条件回归（判据用原始口径；detr 列只用来暴露锚漂移）")
    print(f"{'序列':<20}{'h':>3}{'rev(bp)':>10}{'rev_detr':>10}{'t*':>8}{'t_clean':>9}{'n':>8}"
          f"{'低吸侧':>9}{'高抛侧':>9}{'持续率':>8}")
    for k, label in (("relative_loo", "相对位移"), ("absolute_price", "绝对价格（对照）"),
                     ("relative_incl_self", "相对位移含自身")):
        for h in HORIZONS:
            r = res["P2_events"][k].get(f"h{h}")
            if not r:
                continue
            tc = r["t_clean"] if r["t_clean"] is not None else float("nan")
            print(f"{label if h == HORIZONS[0] else '':<20}{h:>3}{r['rev_bp']:>10.1f}"
                  f"{r['rev_bp_detr']:>10.1f}{r['t_approx']:>8.2f}{tc:>9.2f}{r['n_events']:>8}"
                  f"{r['rev_bp_low']:>9.1f}{r['rev_bp_high']:>9.1f}{r['persist_rate']:>8.1%}")

    print("\nP3  含自身 / 留一（h=20 回归 bp 比）:", res["P3_ratio_incl_over_loo"])
    print("\n按同行数量分档（h=20 条件回归，bp）")
    for r in res["peer_buckets"]:
        print(f"  同行 {r['peers']:>5}  n={r['n']:>7}  rev={r['rev_bp']:>8.1f}")

    print("\n分年（h=20，相对位移留一法）")
    yr = res["P2_events"]["relative_loo"].get("h20", {}).get("by_year", {})
    print("  " + "  ".join(f"{y}:{v['rev_bp']:+.0f}(n={v['n']})" for y, v in yr.items()))
    pos = sum(1 for v in yr.values() if v["rev_bp"] > 0)
    print(f"  正年 {pos}/{len(yr)}")


def render_step1(res: dict) -> None:
    m = res["meta"]
    print(f"\n五臂：时间盒 {m['hold']} 日 / 触发 ±{m['thr1']}σ 与 ±{m['thr2']}σ（段首唯一）"
          f" / 成本 单腿 {m['cost_1leg_bp']}bp、双腿 {m['cost_2leg_bp']}bp")
    print(f"{'臂':<26}{'事件':>7}{'累计':>9}{'年化':>8}{'Sharpe':>8}{'MDD':>9}"
          f"{'暴露日':>10}{'bp/暴露日':>11}{'持续率':>8}{'正年':>7}")
    for k, r in res["arms"].items():
        print(f"{r['label']:<26}{r['n_tranches']:>7}{r['cum_net']*100:>8.1f}%{r['ann_net']*100:>7.2f}%"
              f"{r['sharpe'] if r['sharpe'] is not None else float('nan'):>8.2f}"
              f"{r['mdd']*100:>8.1f}%{r['exposure_days']:>10.0f}"
              f"{r['net_bp_per_expo_day'] if r['net_bp_per_expo_day'] is not None else float('nan'):>11.1f}"
              f"{r['persist_rate'] if r['persist_rate'] is not None else float('nan'):>8.1%}{r['pos_years']:>7}")
    print("\n分年（各臂年净收益，bp，单位是机动仓权重）")
    years = sorted({y for r in res["arms"].values() for y in r["by_year"]})
    print("  臂".ljust(26) + "".join(f"{y:>7}" for y in years))
    for r in res["arms"].values():
        print(f"{r['label']:<22}" + "".join(f"{r['by_year'].get(y, 0):>7.0f}" for y in years))


def render_step2(res: dict) -> None:
    m = res["meta"]
    print(f"\nA 路波动定格：档位 ±{m['ladder']} 档 × 1/10 资金，episode 上限 {m['ep_max']} 日，"
          f"Δ 在 episode 起点冻结")
    print(f"中位 σ20 = {m['median_sigma20']*100:.2f}%  →  k = {m['k_for_2pct']:.2f} 使中位格宽 = 2%")
    print(f"{'臂':<24}{'episode':>8}{'均日':>6}{'均格宽':>8}{'击穿率':>8}{'累计':>9}"
          f"{'年化':>8}{'MDD':>8}{'超额/ep':>10}{'波动斜率':>10}{'t':>7}")
    for r in res["arms"].values():
        st = r["vol_slope_bp"] if r["vol_slope_bp"] is not None else float("nan")
        tt = r["vol_slope_t"] if r["vol_slope_t"] is not None else float("nan")
        print(f"{r['label']:<24}{r['n_episodes']:>8}{r['mean_days']:>6.0f}"
              f"{r['mean_delta_pct']:>7.2f}%{r['breach_rate']:>8.1%}{r['cum']*100:>8.1f}%"
              f"{r['ann']*100:>7.2f}%{r['mdd']*100:>7.1f}%{r['excess_bp_per_ep']:>10.1f}"
              f"{st:>10.1f}{tt:>7.2f}")
    fx = [res["arms"][k] for k in ("F_1.5", "F_2.0", "F_3.0") if k in res["arms"]]
    vv = [res["arms"][k] for k in ("V_k075", "V_k", "V_k15") if k in res["arms"]]
    if fx and vv:
        print("\n参数稳健性（同一族内换参数，读数摆幅）")
        for key, name in (("breach_rate", "击穿率"), ("excess_bp_per_ep", "超额/笔"),
                          ("ann", "年化")):
            f_rng = max(r[key] for r in fx) - min(r[key] for r in fx)
            v_rng = max(r[key] for r in vv) - min(r[key] for r in vv)
            print(f"  {name:<8} 固定格摆幅 {f_rng:>9.4f}   波动定格摆幅 {v_rng:>9.4f}")
    perm = res["arms"].get("V_perm")
    base = res["arms"].get("V_k")
    if perm and base:
        print(f"\n零信号对照：V_k 超额 {base['excess_bp_per_ep']}bp/ep，"
              f"置换σ {perm['excess_bp_per_ep']}bp/ep，"
              f"差 {base['excess_bp_per_ep'] - perm['excess_bp_per_ep']:+.1f}bp")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--step", type=int, default=0, choices=[0, 1, 2])
    ap.add_argument("--min-amt", type=float, default=0.0,
                    help="amt20 门槛（默认 0 = 全部已分类 ETF；5e7 是 F6 可交易档）")
    args = ap.parse_args()
    if args.step == 0:
        res = step0(args.min_amt)
        render(res)
        print(f"\n→ {OUT_JSON.relative_to(ROOT)}")
    elif args.step == 1:
        res = step1(args.min_amt)
        OUT_JSON1.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        render_step1(res)
        print(f"\n→ {OUT_JSON1.relative_to(ROOT)}")
    else:
        res = step2(args.min_amt)
        OUT_JSON2.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        render_step2(res)
        print(f"\n→ {OUT_JSON2.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
