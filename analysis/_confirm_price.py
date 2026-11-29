"""确认的信息价格与赔率核算（卷零的决策补完）

## 为什么写这个

`docs/structural-reversal.md` 证明了：三日确认组 vs 失败组的 20 日收益差 p=0.001。
但它回答的是「能不能分开」，不是「分开值不值」。两个缺口：

1. 收益用的是 `ew_index`（全 A 等权，5000+ 只，不可交易）。可执行标的是沪深300/500/1000 ETF。
   若 +6.6% 里有小盘超额，实盘拿不到。
2. 没有算「等待的价格」：确认组在 T+1..T+3 已经涨掉一部分，等确认的人买在更高位。
   也没算「不进场时钱在赚 4.56%」（511990 真实现金），而不是 0。

本脚本只回答一个问题：
**给定一次冲击日，等 3 天确认再下注，是否比第 1 天直接下注的几何增长率更高？**

## 预注册（跑之前写死，之后不改阈值）

事件定义、确认三条件与 `_regime_reversal_eval.py` 完全一致，不改。

- H1（可分，复核）：确认组 20 日收益（从冲击日 T 收盘起算）> 失败组，置换 p < 0.05。
- H2（值不值，主检验）：等确认的 20 日资金加权期望 > 早进，成本后。
  口径：早进 = T+1 开盘买、T+21 开盘卖；等确认 = 通过则 T+4 开盘买、T+21 开盘卖，
  不通过则整段持现金。现金按年化 4.56%（511990 实测）折算，20 日 = 0.365%。
  单边成本 10bp，两边都扣（进场 + 出场）。
- H3（赔率覆盖）：确认组内盈亏比 b = 平均盈利/平均亏损，
  盈亏平衡胜率 p* = 1/(1+b) < 实际胜率 p，且 EV = p·W − (1−p)·L − 成本 > 现金。
- H4（增量，探索）：三日窗口内的连续特征（回吐比例、波动压缩、收盘位置、
  广度斜率、量能衰减、三日最大回撤）对 20 日收益有增量信息，
  LOO 交叉验证 AUC > 0.55 且 Bonferroni p < 0.00625（8 个特征）。
- 杀死条件：H2 不成立 ⇒ 三日确认不是仓位规则，只能当风险规则；
  若 H3 也不成立 ⇒ 确认组本身不值得下注。
- H5（口径审计，非预注册）：同一事件在 000300/000905/000852/399303 上的结论是否一致。
  若只在某一档成立，结论写在该档上，不外推。

## 口径纪律

- 信号：`ew_index` / `above20` / `amount`（广度面板）。
- 交易：指数**开盘价**。`T+1 开盘`买、`T+21 开盘`卖 = 20 个交易日。
- 标签（决策用）：`close[T+20]/close[T]-1`，回答「这次冲击值不值得参与」。
- 损益（执行用）：`open[T+21]/open[T+1]-1`，回答「进场后赚多少」。
- 两者不可混用；所有表都标 `from_shock` 或 `from_entry`。

用法：
    python analysis/_confirm_price.py
    python analysis/_confirm_price.py --boot 20000
"""
from __future__ import annotations

import argparse
import glob
import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = Path(__file__).with_name("_confirm_price.json")

COST = 0.0010          # 单边 10bp
CASH_ANNUAL = 0.0456   # 511990 真实现金，工作记忆锚点
TRADING_DAYS = 250
CONFIRM_DAYS = 3
HOLD_DAYS = 20
INDICES = {
    "hs300": "000300.SH",
    "csi500": "000905.SH",
    "csi1000": "000852.SH",
    "gz2000": "399303.SZ",
}


# ---------------------------------------------------------------- 数据

def load_panel() -> pd.DataFrame:
    p = pl.read_parquet(DATA / "regime_breadth" / "part.parquet").sort("date").to_pandas()
    p["date"] = pd.to_datetime(p["date"])
    p = p.set_index("date")
    p["d_above"] = p["above20"] - p["above20"].shift(1)
    p["above20_prev"] = p["above20"].shift(1)
    p["up_share"] = p["up"] / (p["up"] + p["down"])
    p["amt_ma20_prev"] = p["amount"].rolling(20).mean().shift(1)
    p["amt_ratio2"] = p["amount"] / p["amt_ma20_prev"]
    p["regime"] = np.where(
        p["above20_prev"] < 0.15, "washout",
        np.where(p["above20_prev"] < 0.35, "repair", "trend"),
    )
    return p


def load_indices() -> dict[str, pd.DataFrame]:
    full = pl.read_parquet(DATA / "backfill_20261117" / "index_daily_full.parquet",
                           columns=["symbol", "date", "open", "high", "low", "close"])
    files = sorted(glob.glob(str(DATA / "kline_index_daily" / "date=*" / "part.parquet")))
    live = pl.scan_parquet(files, extra_columns="ignore").select(
        ["symbol", "date", "open", "high", "low", "close"]
    ).collect()
    live = live.filter(pl.col("date") > full["date"].max())
    df = pl.concat([full, live], how="vertical_relaxed")
    out = {}
    for name, sym in INDICES.items():
        q = df.filter(pl.col("symbol") == sym).sort("date").to_pandas()
        if q.empty:
            continue
        q["date"] = pd.to_datetime(q["date"])
        out[name] = q.set_index("date")[["open", "high", "low", "close"]].dropna()
    return out


# ---------------------------------------------------------------- 事件

@dataclass(frozen=True)
class Params:
    med_ret: float = 0.04
    thrust_pp: float = 0.15
    amt_ratio: float = 1.05
    confirm_days: int = CONFIRM_DAYS
    confirm_add_pp: float = 0.05
    confirm_amt_keep: float = 0.80
    hold_days: int = HOLD_DAYS


def shock_mask(p: pd.DataFrame, prm: Params) -> pd.Series:
    cond = (
        ((p["med_ret"] >= prm.med_ret)
         | ((p["d_above"] >= prm.thrust_pp) & (p["up_share"] >= 0.85)))
        & (p["amt_ratio2"] >= prm.amt_ratio)
    )
    return cond.fillna(False)


def confirm_flags(p: pd.DataFrame, i: int, prm: Params) -> dict:
    """三条各自独立可查，便于正交分解。"""
    j = i + prm.confirm_days
    r, a = p.iloc[i], p.iloc[j]
    win = float(a["ew_index"] / r["ew_index"] - 1)
    need = max(0.30, float(r["above20"]) + prm.confirm_add_pp)
    amt_keep = float(p.iloc[i + 1:j + 1]["amount"].mean() / r["amount"])
    s_price = win > 0
    s_breadth = float(a["above20"]) >= need
    s_vol = amt_keep >= prm.confirm_amt_keep
    return {
        "win3": win,
        "above3": float(a["above20"]),
        "above_need": need,
        "amt_keep": amt_keep,
        "s_price": bool(s_price),
        "s_breadth": bool(s_breadth),
        "s_vol": bool(s_vol),
        "confirmed": bool(s_price and s_breadth and s_vol),
    }


def build_events(p: pd.DataFrame, idx: dict[str, pd.DataFrame], prm: Params) -> pd.DataFrame:
    base = idx["hs300"]
    dates = [d for d in p.index if d in base.index]
    p = p.loc[dates]
    sh = shock_mask(p, prm).reindex(dates).fillna(False)
    n = len(dates)

    # 10 日内去重取第一次（与卷零一致）
    picks, last = [], -99
    for i in range(n):
        if bool(sh.iloc[i]) and i - last > 10:
            picks.append(i)
            last = i

    px = {k: v.reindex(dates) for k, v in idx.items()}
    rows = []
    for i in picks:
        if i + prm.confirm_days + 60 >= n:
            continue
        f = confirm_flags(p, i, prm)
        r0 = p.iloc[i]
        ew = p["ew_index"].values
        # 三日窗口的连续特征（用可交易指数，不用等权指数）
        o, h, l, c = (base["open"].values, base["high"].values,
                      base["low"].values, base["close"].values)
        w = slice(i + 1, i + prm.confirm_days + 1)
        ret1 = float(ew[i] / ew[i - 1] - 1)
        micro = np.abs(np.diff(ew[i - 1:i + prm.confirm_days + 1]) / ew[i - 1:i + prm.confirm_days])
        rng = np.maximum(h[w] - l[w], 1e-9)
        row = {
            "i": i, "date": dates[i],
            "regime": str(r0["regime"]),
            "above0": float(r0["above20"]),
            "above_prev": float(r0["above20_prev"]),
            "shock_ret": float(r0["ew_ret"]),
            "shock_med": float(r0["med_ret"]),
            "shock_amt_ratio": float(r0["amt_ratio2"]),
            "shock_limitup": int(r0["limit_up"]),
            "pos250": float(r0["hs300_pos250"]) if pd.notna(r0["hs300_pos250"]) else np.nan,
            # 三日特征
            "giveback": float(-f["win3"] / max(abs(ret1), 1e-4)) if ret1 > 0 else np.nan,
            "vol_compress": float(micro.mean() / max(abs(ret1), 1e-4)),
            "close_loc3": float(np.mean((c[w] - l[w]) / rng)),
            "breadth_slope": float((p["above20"].iloc[i + 3] - r0["above20"]) / prm.confirm_days),
            "amt_decay": float(p["amount"].iloc[i + 3] / r0["amount"]),
            "max_dd3": float(l[w].min() / c[i] - 1),
            **{k: f[k] for k in ("win3", "above3", "above_need", "amt_keep",
                                 "s_price", "s_breadth", "s_vol", "confirmed")},
        }
        # 多指数、多口径
        for name, q in px.items():
            if q is None or pd.isna(q["open"].iloc[i + 1]):
                continue
            oq = q["open"].values
            cq = q["close"].values
            row[f"{name}_from_shock_20"] = float(cq[i + 20] / cq[i] - 1)
            row[f"{name}_from_entry_20"] = float(oq[i + 21] / oq[i + 1] - 1)
            row[f"{name}_from_confirm_17"] = float(oq[i + 21] / oq[i + 4] - 1)
            row[f"{name}_drift3"] = float(oq[i + 4] / oq[i + 1] - 1)
            # 执行时点四档：同一退出日 open[T+21]
            row[f"{name}_gap_next"] = float(oq[i + 1] / cq[i] - 1)      # 收盘→次日开盘
            row[f"{name}_E0_shock_close"] = float(oq[i + 21] / cq[i] - 1)   # 不可执行基准
            row[f"{name}_E1_next_open"] = float(oq[i + 21] / oq[i + 1] - 1)
            row[f"{name}_E2_next_close"] = float(oq[i + 21] / cq[i + 1] - 1)
            row[f"{name}_E3_confirm_open"] = float(oq[i + 21] / oq[i + 4] - 1)
            row[f"{name}_tail"] = float(cq[i + 20] / oq[i + 21] - 1)
        ewv = p["ew_index"].values
        for h in (5, 10, 20, 40, 60):
            row[f"ew_from_shock_{h}"] = float(ewv[i + h] / ewv[i] - 1) if i + h < n else np.nan
        rows.append(row)
    d = pd.DataFrame(rows)
    d["date"] = pd.to_datetime(d["date"])
    d["year"] = d["date"].dt.year
    return d


# ---------------------------------------------------------------- 统计工具

def cash(days: int) -> float:
    return CASH_ANNUAL * days / TRADING_DAYS


def perm_test(a: np.ndarray, b: np.ndarray, rng: np.random.Generator, n: int = 20000) -> dict:
    """单侧：a 的均值 > b 的均值。"""
    obs = float(np.mean(a) - np.mean(b))
    pool = np.concatenate([a, b])
    na = len(a)
    cnt = 0
    for _ in range(n):
        rng.shuffle(pool)
        if float(pool[:na].mean() - pool[na:].mean()) >= obs:
            cnt += 1
    return {"diff": obs, "p": (cnt + 1) / (n + 1), "n_a": na, "n_b": len(b)}


def clusters(pos_values, gap: int = 20) -> np.ndarray:
    """事件簇：相邻事件的「位置索引」间隔 > gap 则新簇。pos_values 已按时间排序。"""
    v = np.asarray(pos_values, dtype=int)
    lab = np.zeros(len(v), dtype=int)
    cur = 0
    prev = -10 ** 9
    for k, x in enumerate(v):
        if x - prev > gap:
            cur += 1
        lab[k] = cur
        prev = x
    return lab


def boot_diff(a: np.ndarray, b: np.ndarray, lab_a: np.ndarray, lab_b: np.ndarray,
              n: int, rng: np.random.Generator) -> dict:
    """a/b 两组各自按簇重抽，返回差值分布与 p。"""
    def draw(v, lab):
        u = np.unique(lab)
        pick = rng.choice(u, size=len(u), replace=True)
        parts = [v[lab == x] for x in pick]
        return np.concatenate(parts)
    obs = float(np.mean(a) - np.mean(b))
    diffs = np.array([draw(a, lab_a).mean() - draw(b, lab_b).mean() for _ in range(n)])
    return {
        "diff": obs,
        "ci90": [float(np.quantile(diffs, 0.05)), float(np.quantile(diffs, 0.95))],
        "p_le0": float((diffs <= 0).mean()),
        "p_ge0": float((diffs >= 0).mean()),
    }


def summarize(v: np.ndarray) -> dict:
    v = v[np.isfinite(v)]
    if len(v) == 0:
        return {}
    return {
        "n": int(len(v)),
        "mean": float(np.mean(v)),
        "median": float(np.median(v)),
        "std": float(np.std(v, ddof=1)),
        "hit": float((v > 0).mean()),
        "min": float(np.min(v)),
        "p05": float(np.quantile(v, 0.05)),
        "p95": float(np.quantile(v, 0.95)),
        "max": float(np.max(v)),
    }


def ev_block(r: np.ndarray, p_win: float | None = None) -> dict:
    """组内赔率核算。r 是已实现收益（小数）。"""
    r = r[np.isfinite(r)]
    w, l = r[r > 0], r[r <= 0]
    p = float(len(w) / len(r))
    W = float(w.mean()) if len(w) else 0.0
    L = float(-l.mean()) if len(l) else 0.0
    b = W / L if L > 0 else np.inf
    p_star = 1 / (1 + b) if np.isfinite(b) else 0.0
    return {
        "n": int(len(r)), "p_win": p, "avg_win": W, "avg_loss": L,
        "b": float(b), "p_star": float(p_star),
        "edge": float(p - p_star),
        "ev": float(r.mean()),
        "ev_median_component": float(np.median(r)),
    }


def kelly(r: np.ndarray, r_cash: float, grid: np.ndarray) -> dict:
    """单事件资金比例 f 的经验几何增长最优解。"""
    r = r[np.isfinite(r)]
    g = np.array([np.mean(np.log1p(f * r + (1 - f) * r_cash)) for f in grid])
    k = int(np.argmax(g))
    return {
        "f_star": float(grid[k]),
        "g_star": float(g[k]),
        "g_at_0": float(g[0]),
        "curve": {"f": grid.tolist(), "g": g.tolist()},
    }


def _fit_logit(X: np.ndarray, y: np.ndarray, l2: float = 1e-4, iters: int = 40) -> np.ndarray:
    """IRLS，不依赖 scipy。"""
    n, k = X.shape
    Xb = np.hstack([np.ones((n, 1)), X])
    w = np.zeros(k + 1)
    pen = l2 * np.diag(np.r_[0.0, np.ones(k)])
    for _ in range(iters):
        z = Xb @ w
        p = 1.0 / (1.0 + np.exp(-np.clip(z, -30, 30)))
        W = np.maximum(p * (1 - p), 1e-6)
        g = Xb.T @ (p - y) + pen @ w
        H = Xb.T @ (Xb * W[:, None]) + pen
        step = np.linalg.solve(H + 1e-8 * np.eye(k + 1), g)
        w -= step
        if np.max(np.abs(step)) < 1e-9:
            break
    return w


def loo_auc(X: np.ndarray, y: np.ndarray) -> float:
    """留一交叉验证的 AUC（手写 logistic，避免 sklearn 依赖）。"""
    n, k = X.shape
    pred = np.empty(n)
    for i in range(n):
        m = np.ones(n, dtype=bool)
        m[i] = False
        Xt, yt = X[m], y[m]
        mu, sd = Xt.mean(0), Xt.std(0) + 1e-9
        Z = (Xt - mu) / sd
        w = _fit_logit(Z, yt)
        zi = ((X[i] - mu) / sd) @ w[1:] + w[0]
        pred[i] = 1 / (1 + np.exp(-zi))
    # AUC
    order = np.argsort(pred)
    ranks = np.empty(n)
    ranks[order] = np.arange(1, n + 1)
    n1 = int(y.sum())
    n0 = n - n1
    if n1 == 0 or n0 == 0:
        return float("nan")
    return float((ranks[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


# ---------------------------------------------------------------- 主分析

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--boot", type=int, default=20000)
    args = ap.parse_args()
    rng = np.random.default_rng(20261129)

    p = load_panel()
    idx = load_indices()
    prm = Params()
    d = build_events(p, idx, prm)
    d.to_csv(Path(__file__).with_name("_confirm_events.csv"), index=False)

    res: dict = {"params": asdict(prm), "cost": COST, "cash_annual": CASH_ANNUAL,
                 "n_events": int(len(d)), "n_confirmed": int(d["confirmed"].sum())}

    conf, fail = d[d["confirmed"]], d[~d["confirmed"]]
    lab_c = clusters(conf["i"], 20)
    lab_f = clusters(fail["i"], 20)
    res["clusters"] = {"confirmed": int(lab_c.max() if len(lab_c) else 0),
                       "failed": int(lab_f.max() if len(lab_f) else 0)}

    # ---- 1. 可分性：多指数 × 多口径
    sep = {}
    for name in INDICES:
        col_shock = f"{name}_from_shock_20"
        col_entry = f"{name}_from_entry_20"
        if col_shock not in d:
            continue
        a = conf[col_shock].values
        b = fail[col_shock].values
        pt = perm_test(a, b, rng, args.boot)
        bb = boot_diff(a, b, lab_c, lab_f, max(2000, args.boot // 10), rng)
        sep[name] = {
            "from_shock_20": {"conf": summarize(a), "fail": summarize(b),
                              "perm_p": pt["p"], "diff": pt["diff"],
                              "block_ci90": bb["ci90"]},
            "from_entry_20": {"conf": summarize(conf[col_entry].values),
                              "fail": summarize(fail[col_entry].values)},
            # 不重叠：三日窗口之后的 17 日（标签不含 drift3）
            "after_confirm_17": {
                "conf": summarize(conf[f"{name}_from_confirm_17"].values),
                "fail": summarize(fail[f"{name}_from_confirm_17"].values),
                "perm_p": perm_test(conf[f"{name}_from_confirm_17"].values,
                                    fail[f"{name}_from_confirm_17"].values, rng, args.boot)["p"],
            },
        }
    res["separability"] = sep

    # 等权口径复核（卷零的原始数字）
    res["ew_recheck"] = {
        h: {"conf": summarize(conf[f"ew_from_shock_{h}"].values),
            "fail": summarize(fail[f"ew_from_shock_{h}"].values),
            "perm_p": perm_test(conf[f"ew_from_shock_{h}"].values,
                                fail[f"ew_from_shock_{h}"].values, rng, 5000)["p"]}
        for h in (5, 10, 20, 40, 60)
    }

    # ---- 2. 信息的价格：等待 3 天付出/避免了什么
    price = {}
    for name in INDICES:
        if f"{name}_drift3" not in d:
            continue
        price[name] = {
            "drift3_conf": summarize(conf[f"{name}_drift3"].values),
            "drift3_fail": summarize(fail[f"{name}_drift3"].values),
            "drift3_all": summarize(d[f"{name}_drift3"].values),
        }
    res["price_of_wait"] = price

    # ---- 3. H2：两个策略的期望（20 日资金，含现金）
    strat = {}
    for name in INDICES:
        cs = f"{name}_from_entry_20"
        cc = f"{name}_from_confirm_17"
        if cs not in d:
            continue
        c20 = cash(HOLD_DAYS)
        c17 = cash(HOLD_DAYS - CONFIRM_DAYS)
        # 早进：每次满仓 20 日
        r_early = d[cs].values - 2 * COST
        # 等确认：确认才 17 日，否则 20 日现金
        r_wait = np.where(d["confirmed"].values,
                          d[cc].values - 2 * COST,
                          c20)
        # 等确认但用 20 日现金扣掉 17 日现金（口径对齐：同一笔钱占用 20 日）
        excess_early = r_early - c20
        excess_wait = r_wait - c20
        strat[name] = {
            "early": {"gross_mean": float(np.nanmean(d[cs].values)),
                      "net_mean": float(np.nanmean(r_early)),
                      "excess_mean": float(np.nanmean(excess_early)),
                      "per_day": float(np.nanmean(excess_early) / HOLD_DAYS),
                      "sharpe_event": float(np.nanmean(excess_early) /
                                            (np.nanstd(excess_early, ddof=1) + 1e-12))},
            "wait": {"gross_mean": float(np.nanmean(r_wait + 2 * COST * d["confirmed"].values)),
                     "net_mean": float(np.nanmean(r_wait)),
                     "excess_mean": float(np.nanmean(excess_wait)),
                     "per_day": float(np.nanmean(excess_wait) / HOLD_DAYS),
                     "sharpe_event": float(np.nanmean(excess_wait) /
                                           (np.nanstd(excess_wait, ddof=1) + 1e-12))},
            "wait_minus_early": float(np.nanmean(excess_wait) - np.nanmean(excess_early)),
        }
    res["strategy"] = strat

    # ---- 3b 执行时点：退出日相同（T+21 开盘），只有买入价不同
    exe = {}
    for name in INDICES:
        if f"{name}_E1_next_open" not in d:
            continue
        row = {}
        for tag in ("E0_shock_close", "E1_next_open", "E2_next_close", "E3_confirm_open"):
            c = f"{name}_{tag}"
            row[tag] = {
                "conf": summarize(conf[c].values - 2 * COST),
                "fail": summarize(fail[c].values - 2 * COST),
                "all": summarize(d[c].values - 2 * COST),
            }
        for tag, sub in (("conf", conf), ("fail", fail), ("all", d)):
            row[f"gap_next_{tag}"] = summarize(sub[f"{name}_gap_next"].values)
        row["identity_resid"] = float(np.nanmean(
            (1 + d[f"{name}_from_shock_20"].values)
            - (1 + d[f"{name}_gap_next"].values) * (1 + d[f"{name}_E1_next_open"].values)
            * (1 + d[f"{name}_tail"].values)))
        exe[name] = row
    res["exec_points"] = exe

    # ---- 3c 信息的价格曲线：确认窗口 k 日，k=0 表示不等
    def curve_for(name: str, ks=(0, 1, 2, 3, 4, 5, 7, 10)) -> list[dict]:
        o = px_o[name]; c = px_c[name]; n_ = len(c)
        out = []
        c20 = cash(HOLD_DAYS)
        for k in ks:
            if k == 0:
                ret = o[EV_I + 1 + 21] / o[EV_I + 1] - 1 if False else None
            out_k = []
            for ii in EV_I:
                if k == 0:
                    buy_i, dec_i = ii + 1, ii
                else:
                    dec_i, buy_i = ii + k, ii + k + 1
                if dec_i + 1 >= n_ or buy_i + (HOLD_DAYS - k) >= n_:
                    continue
                if k == 0:
                    ok = True
                else:
                    win = p["ew_index"].values[dec_i] / p["ew_index"].values[ii] - 1
                    need = max(0.30, p["above20"].values[ii] + 0.05)
                    ab = p["above20"].values[dec_i]
                    amt = p["amount"].values[ii + 1:dec_i + 1].mean() / p["amount"].values[ii]
                    ok = (win > 0) and (ab >= need) and (amt >= 0.80)
                sell_i = ii + 21
                r = o[sell_i] / o[buy_i] - 1
                out_k.append((ok, r))
            if not out_k:
                continue
            arr = np.array([(1, r) if ok else (0, 0.0) for ok, r in out_k], dtype=float)
            ok = arr[:, 0].astype(bool); r = arr[:, 1]
            net = np.where(ok, r - 2 * COST, c20)
            ex = net - c20
            out.append({
                "k": k, "n": int(len(net)), "confirm_rate": float(ok.mean()),
                "ret_conf": float(np.nanmean(r[ok])) if ok.any() else None,
                "ret_all_net": float(np.nanmean(net)),
                "excess": float(np.nanmean(ex)),
                "annualized_excess": float(np.nanmean(ex) * (TRADING_DAYS / HOLD_DAYS)),
                "sharpe_event": float(np.nanmean(ex) / (np.nanstd(ex, ddof=1) + 1e-12)),
                "sharpe_ann": float(np.nanmean(ex) / (np.nanstd(ex, ddof=1) + 1e-12)
                                    * np.sqrt(TRADING_DAYS / HOLD_DAYS)),
            })
        return out

    px_o = {k: v["open"].values for k, v in idx.items()}
    px_c = {k: v["close"].values for k, v in idx.items()}
    EV_I = d["i"].values
    curve = {name: curve_for(name) for name in INDICES if name in px_o}
    res["info_price_curve"] = curve

    # ---- 3d 可交易期（2014 起）与成本敏感性
    def sub_check(name: str, since: str, ks=(0, 2, 3)) -> dict:
        o = px_o[name]; n_ = len(o)
        sel = [int(ii) for ii, dt in zip(d["i"].values, d["date"].values)
               if pd.Timestamp(dt) >= pd.Timestamp(since)]
        out = {}
        for k in ks:
            rows = []
            for ii in sel:
                if k == 0:
                    buy_i, sell_i = ii + 1, ii + 21
                    ok = True
                else:
                    buy_i, sell_i = ii + k + 1, ii + 21
                    dec_i = ii + k
                    win = p["ew_index"].values[dec_i] / p["ew_index"].values[ii] - 1
                    need = max(0.30, p["above20"].values[ii] + 0.05)
                    amt = p["amount"].values[ii + 1:dec_i + 1].mean() / p["amount"].values[ii]
                    ok = (win > 0) and (p["above20"].values[dec_i] >= need) and (amt >= 0.80)
                if sell_i >= n_:
                    continue
                rows.append((ok, o[sell_i] / o[buy_i] - 1))
            if not rows:
                continue
            arr = np.array([(1, r) if ok else (0, 0.0) for ok, r in rows], dtype=float)
            okv, r = arr[:, 0].astype(bool), arr[:, 1]
            c20 = cash(HOLD_DAYS)
            ex = np.where(okv, r - 2 * COST, c20) - c20
            out[f"k{k}"] = {"n": int(len(rows)), "confirm": float(okv.mean()),
                            "excess": float(np.nanmean(ex)),
                            "sharpe_ann": float(np.nanmean(ex) /
                                                (np.nanstd(ex, ddof=1) + 1e-12)
                                                * np.sqrt(TRADING_DAYS / HOLD_DAYS))}
        return out

    res["tradable_2014"] = {nm: sub_check(nm, "2014-01-01") for nm in INDICES if nm in px_o}

    # 成本敏感性（k=0 与 k=3）
    cost_sens = {}
    for name in INDICES:
        if f"{name}_from_entry_20" not in d:
            continue
        row = {}
        for c_bp in (5, 10, 20, 30):
            c_ = c_bp / 10000
            e0 = np.nanmean(d[f"{name}_from_entry_20"].values - 2 * c_)
            ok = d["confirmed"].values
            w = np.where(ok, d[f"{name}_from_confirm_17"].values - 2 * c_, cash(HOLD_DAYS))
            row[f"{c_bp}bp"] = {"early": float(e0), "wait": float(np.nanmean(w))}
        cost_sens[name] = row
    res["cost_sensitivity"] = cost_sens

    # ---- 4. H3：赔率覆盖
    odds = {}
    for name in INDICES:
        for tag, sub in (("conf", conf), ("all", d)):
            col = f"{name}_from_confirm_17" if tag == "conf" else f"{name}_from_entry_20"
            if col not in d:
                continue
            e = ev_block(sub[col].values - 2 * COST)
            k = kelly(sub[col].values - 2 * COST, cash(HOLD_DAYS), np.linspace(0, 3.0, 301))
            e["kelly_f"] = k["f_star"]
            e["kelly_g"] = k["g_star"]
            e["g_at_0"] = k["g_at_0"]
            odds[f"{name}_{tag}"] = e
    res["odds"] = odds

    # ---- 5. 混淆矩阵（标签 = 从冲击日起 20 日是否为正）
    cm = {}
    for name in INDICES:
        y = (d[f"{name}_from_shock_20"].values > 0)
        yhat = d["confirmed"].values
        tp = int((y & yhat).sum()); fp = int((~y & yhat).sum())
        fn = int((y & ~yhat).sum()); tn = int((~y & ~yhat).sum())
        cm[name] = {"tp": tp, "fp": fp, "fn": fn, "tn": tn,
                    "precision": tp / max(tp + fp, 1), "recall": tp / max(tp + fn, 1),
                    "accuracy": (tp + tn) / max(len(y), 1),
                    "base_rate": float(y.mean())}
    res["confusion"] = cm

    # ---- 6. 三条件的正交贡献
    ort = {}
    for name in INDICES:
        y = (d[f"{name}_from_shock_20"].values > 0)
        rt = d[f"{name}_from_entry_20"].values
        ort[name] = {}
        for cond in ("s_price", "s_breadth", "s_vol", "confirmed"):
            m = d[cond].values.astype(bool)
            ort[name][cond] = {
                "n": int(m.sum()),
                "label_rate": float(y[m].mean()) if m.any() else None,
                "ret_mean": float(rt[m].mean()) if m.any() else None,
                "ret_mean_off": float(rt[~m].mean()),
            }
        # 8 种组合
        combo = []
        for bits in range(8):
            sp, sb, sv = bool(bits & 1), bool(bits & 2), bool(bits & 4)
            m = (d["s_price"].values == sp) & (d["s_breadth"].values == sb) & (d["s_vol"].values == sv)
            if m.sum() >= 3:
                combo.append({"sp": sp, "sb": sb, "sv": sv, "n": int(m.sum()),
                              "ret": float(rt[m].mean()), "hit": float(y[m].mean())})
        ort[name]["combos"] = sorted(combo, key=lambda x: -x["ret"])
    res["orthogonal"] = ort

    # ---- 6b 假阴性专项：价格过、广度不过（等确认会踏空的那批）
    fn = {}
    for name in INDICES:
        if f"{name}_from_entry_20" not in d:
            continue
        m = d["s_price"].values & (~d["s_breadth"].values)
        q = d[m]
        if len(q) < 3:
            continue
        fn[name] = {
            "n": int(m.sum()),
            "ret_entry": float(np.nanmean(q[f"{name}_from_entry_20"].values)),
            "ret_shock": float(np.nanmean(q[f"{name}_from_shock_20"].values)),
            "drift3": float(np.nanmean(q[f"{name}_drift3"].values)),
            "gap": float(np.nanmean(q[f"{name}_gap_next"].values)),
            "hit": float(np.nanmean(q[f"{name}_from_entry_20"].values > 0)),
            "regime": q["regime"].value_counts().to_dict(),
            "by_regime": {r: {"n": int(len(g)),
                              "ret": float(np.nanmean(g[f"{name}_from_entry_20"].values))}
                          for r, g in q.groupby("regime")},
        }
    res["false_negative"] = fn

    # ---- 7. 连续特征：单调性 + LOO AUC
    feats = ["giveback", "vol_compress", "close_loc3", "breadth_slope",
             "amt_decay", "max_dd3", "shock_ret", "pos250"]
    feat = {}
    for name in ["hs300", "csi1000"]:
        if f"{name}_from_entry_20" not in d:
            continue
        y = (d[f"{name}_from_confirm_17"].values > 0).astype(float)
        rt = d[f"{name}_from_confirm_17"].values
        sub = {}
        for f in feats:
            v = d[f].values.astype(float)
            m = np.isfinite(v) & np.isfinite(rt)
            if m.sum() < 40:
                continue
            ra = pd.Series(v[m]).rank().values
            rb = pd.Series(rt[m]).rank().values
            rho = float(np.corrcoef(ra, rb)[0, 1])
            q = pd.qcut(pd.Series(v[m]), 4, labels=False, duplicates="drop")
            by = pd.DataFrame({"r": rt[m], "q": q}).groupby("q")["r"].agg(["mean", "count"])
            sub[f] = {"spearman": rho, "n": int(m.sum()),
                      "quartile_mean": by["mean"].round(4).tolist(),
                      "monotone": bool(np.all(np.diff(by["mean"].values) > 0) or
                                       np.all(np.diff(by["mean"].values) < 0))}
        X = d[feats].values.astype(float)
        m = np.isfinite(X).all(1) & np.isfinite(rt)
        if m.sum() >= 50:
            sub["_loo_auc_all"] = loo_auc(X[m], y[m])
        feat[name] = sub
    res["features"] = feat

    # ---- 7b 控制「三日漂移」后的增量信息：残差相关 + AUC 提升
    ortho = {}
    for name in ["hs300", "csi1000"]:
        if f"{name}_from_entry_20" not in d:
            continue
        rt = d[f"{name}_from_confirm_17"].values
        base = d[f"{name}_drift3"].values
        mb = np.isfinite(rt) & np.isfinite(base)
        sub = {"_loo_auc_drift3_only": loo_auc(base[mb].reshape(-1, 1),
                                               (rt[mb] > 0).astype(float)),
               "_n": int(mb.sum())}
        for f in feats:
            v = d[f].values.astype(float)
            m = np.isfinite(v) & mb
            if m.sum() < 40:
                continue
            X = np.column_stack([np.ones(m.sum()), base[m]])
            beta = np.linalg.lstsq(X, v[m], rcond=None)[0]
            resid = v[m] - X @ beta
            ra = pd.Series(resid).rank().values
            rb = pd.Series(rt[m]).rank().values
            r0 = pd.Series(v[m]).rank().values
            sub[f] = {
                "raw_rho": float(np.corrcoef(r0, rb)[0, 1]),
                "resid_rho": float(np.corrcoef(ra, rb)[0, 1]),
                "resid_frac": float(np.var(resid) / max(np.var(v[m]), 1e-12)),
            }
        ortho[name] = sub
    res["features_orthogonal"] = ortho

    # ---- 8. 稳健性
    rob = {}
    # 8a 逐年剔除
    loyo = []
    for yr in sorted(d["year"].unique()):
        s = d[d["year"] != yr]
        a = s[s["confirmed"]]["hs300_from_shock_20"].values
        b = s[~s["confirmed"]]["hs300_from_shock_20"].values
        loyo.append({"year": int(yr), "n": int(len(s)), "diff": float(a.mean() - b.mean()),
                     "p": perm_test(a, b, rng, 2000)["p"]})
    rob["leave_one_year_out"] = loyo
    # 8b 阈值网格（确认三条件）
    grid = []
    for add in (0.0, 0.05, 0.10):
        for keep in (0.7, 0.8, 0.9):
            for floor in (0.25, 0.30, 0.35):
                need_v = np.maximum(floor, d["above0"].values + add)
                m = ((d["win3"].values > 0) & (d["above3"].values >= need_v)
                     & (d["amt_keep"].values >= keep))
                if m.sum() < 15 or (~m).sum() < 15:
                    continue
                a = d["hs300_from_entry_20"].values[m]
                b = d["hs300_from_entry_20"].values[~m]
                grid.append({"add": add, "keep": keep, "floor": floor,
                             "n_conf": int(m.sum()), "ret_conf": float(a.mean()),
                             "ret_fail": float(b.mean()), "diff": float(a.mean() - b.mean())})
    rob["threshold_grid"] = sorted(grid, key=lambda x: -x["diff"])[:12]
    rob["threshold_grid_n"] = len(grid)
    # 8c 分档
    reg = []
    for r in ("washout", "repair", "trend"):
        s = d[d["regime"] == r]
        for c in (True, False):
            q = s[s["confirmed"] == c]
            if len(q) >= 3:
                reg.append({"regime": r, "conf": c, "n": int(len(q)),
                            "from_entry_20": float(q["hs300_from_entry_20"].mean()),
                            "from_confirm_17": float(q["hs300_from_confirm_17"].mean())
                            if c else None,
                            "drift3": float(q["hs300_drift3"].mean())})
    rob["by_regime"] = reg
    res["robust"] = rob

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=float), encoding="utf-8")

    # ---------------------------------------------------------------- 报告
    def f(x, nd=2):
        return "n/a" if x is None or (isinstance(x, float) and not np.isfinite(x)) else f"{x*100:.{nd}f}%"

    print(f"事件 {len(d)}，确认 {int(d['confirmed'].sum())} / 失败 {int((~d['confirmed']).sum())}")
    print(f"簇：确认 {res['clusters']['confirmed']}，失败 {res['clusters']['failed']}")
    print("\n== 1 可分性 ==")
    print(f"{'指数':10}{'口径':>16}{'确认':>9}{'失败':>9}{'差':>9}{'perm p':>9}")
    for k, v in sep.items():
        for tag, name_cn in (("from_shock_20", "20日(含重叠)"),
                             ("after_confirm_17", "确认后17日(净)")):
            a = v[tag]["conf"]; b = v[tag]["fail"]
            print(f"{k:10}{name_cn:>16}{f(a['mean']):>9}{f(b['mean']):>9}"
                  f"{f(a['mean']-b['mean']):>9}{v[tag]['perm_p']:>9.3f}")

    print("\n== 2 等权口径复核（卷零的数）==")
    for h, v in res["ew_recheck"].items():
        print(f"  {h:>2}日  确认 {f(v['conf']['mean']):>8}  失败 {f(v['fail']['mean']):>8}  p={v['perm_p']:.3f}")

    print("\n== 3 等待的价格（T+1 开盘 → T+4 开盘）==")
    for k, v in price.items():
        print(f"  {k:10} 确认 {f(v['drift3_conf']['mean']):>8}  失败 {f(v['drift3_fail']['mean']):>8}"
              f"  全体 {f(v['drift3_all']['mean']):>8}")

    print("\n== 4 两个策略（20 日资金，已扣现金 0.365% 与双边 20bp）==")
    for k, v in strat.items():
        e, w = v["early"], v["wait"]
        print(f"  {k:10} 早进净 {f(e['net_mean']):>8} (超额 {f(e['excess_mean']):>7})"
              f" | 等确认净 {f(w['net_mean']):>8} (超额 {f(w['excess_mean']):>7})"
              f" | Δ {f(v['wait_minus_early']):>8}")

    print("\n== 4b 执行时点（退出同一日 T+21 开盘，买价不同；扣双边 20bp）==")
    for name, v in exe.items():
        g = v["gap_next_all"]
        print(f"  [{name}] 隔夜跳空 全体 {f(g['mean']):>7} 中位 {f(g['median']):>7}"
              f" | 确认 {f(v['gap_next_conf']['mean']):>7} 失败 {f(v['gap_next_fail']['mean']):>7}")
        for tag in ("E0_shock_close", "E1_next_open", "E2_next_close", "E3_confirm_open"):
            a = v[tag]["conf"]["mean"]; b = v[tag]["fail"]["mean"]; c = v[tag]["all"]["mean"]
            print(f"      {tag:18} 确认 {f(a):>8}  失败 {f(b):>8}  全体 {f(c):>8}")

    print("\n== 4d 信息的价格曲线（确认窗口 k 日；k=0 为不等）==")
    for name, rows in curve.items():
        print(f"  [{name}]")
        for r in rows:
            print(f"    k={r['k']:>2} 确认率 {r['confirm_rate']*100:>5.1f}%"
                  f" 确认组 {f(r['ret_conf']):>8} 资金加权 {f(r['ret_all_net']):>8}"
                  f" 超额 {f(r['excess']):>7} 折年 {f(r['annualized_excess']):>7}"
                  f" 年化Sharpe {r['sharpe_ann']:>5.2f}")

    print("\n== 4e 可交易期（2014-01 起）==")
    for name, v in res["tradable_2014"].items():
        parts = [f"{k}: n={x['n']} 确认{x['confirm']*100:.0f}% 超额{f(x['excess'])} Sharpe{x['sharpe_ann']:.2f}"
                 for k, x in v.items()]
        print(f"  {name:10} " + " | ".join(parts))
    print("\n== 4f 成本敏感性（20 日，单边 bp）==")
    for name, v in cost_sens.items():
        print(f"  {name:10} 早进 " + " ".join(f"{k}:{f(x['early'])}" for k, x in v.items())
              + " | 等确认 " + " ".join(f"{k}:{f(x['wait'])}" for k, x in v.items()))

    print("\n== 4c 假阴性：价格过、广度不过（等确认会丢掉的那批）==")
    for name, v in fn.items():
        print(f"  {name:10} n={v['n']:>2} 20日 {f(v['ret_entry']):>8} (从冲击日 {f(v['ret_shock']):>8})"
              f" 三日 {f(v['drift3']):>7} 跳空 {f(v['gap']):>7} 命中 {v['hit']*100:>5.1f}%")

    print("\n== 5 赔率（确认组，17 日）==")
    for k, v in odds.items():
        if not k.endswith("_conf"):
            continue
        print(f"  {k:14} n={v['n']:>3} 胜率 {v['p_win']*100:>5.1f}% 均盈 {f(v['avg_win']):>6}"
              f" 均亏 {f(v['avg_loss']):>6} b={v['b']:>5.2f} p*={v['p_star']*100:>5.1f}%"
              f" edge={v['edge']*100:>+5.1f}pp Kelly={v['kelly_f']:.2f}")

    print("\n== 6 混淆矩阵（标签=从冲击日 20 日正）==")
    for k, v in cm.items():
        print(f"  {k:10} TP{v['tp']:>3} FP{v['fp']:>3} FN{v['fn']:>3} TN{v['tn']:>3}"
              f" | 精确 {v['precision']*100:>5.1f}% 召回 {v['recall']*100:>5.1f}%"
              f" 准确 {v['accuracy']*100:>5.1f}% 基准 {v['base_rate']*100:>5.1f}%")

    print("\n== 7 三条件组合（按 17 日收益排序）==")
    for name in ("hs300", "csi1000"):
        if name not in ort:
            continue
        print(f"  [{name}]")
        for c in ort[name]["combos"]:
            print(f"    P={int(c['sp'])} B={int(c['sb'])} V={int(c['sv'])} n={c['n']:>3}"
                  f" 17日 {f(c['ret']):>8} 命中 {c['hit']*100:>5.1f}%")

    print("\n== 8 连续特征（HS300 17 日）==")
    if "hs300" in feat:
        for k, v in feat["hs300"].items():
            if k.startswith("_"):
                print(f"    LOO AUC(8 特征) = {v:.3f}")
                continue
            print(f"    {k:14} ρ={v['spearman']:>+6.3f} 四分位 {[f(x) for x in v['quartile_mean']]}"
                  f" 单调={v['monotone']}")

    print("\n== 8b 控制三日漂移后的增量（残差 ρ）==")
    for name, v in ortho.items():
        print(f"  [{name}] 只用三日漂移 LOO AUC={v['_loo_auc_drift3_only']:.3f}  n={v['_n']}")
        for k, x in v.items():
            if k.startswith("_"):
                continue
            print(f"    {k:14} 原始 ρ={x['raw_rho']:>+6.3f} → 残差 ρ={x['resid_rho']:>+6.3f}"
                  f" (残差占方差 {x['resid_frac']*100:>4.0f}%)")

    print("\n== 9 稳健性 ==")
    signs = sum(1 for x in rob["leave_one_year_out"] if x["diff"] > 0)
    print(f"  LOYO：{signs}/{len(rob['leave_one_year_out'])} 年剔除后差仍为正")
    print(f"  阈值网格 {rob['threshold_grid_n']} 组，前 5：")
    for g in rob["threshold_grid"][:5]:
        print(f"    add={g['add']:.2f} keep={g['keep']:.1f} floor={g['floor']:.2f}"
              f" n={g['n_conf']:>3} 确认 {f(g['ret_conf']):>8} 失败 {f(g['ret_fail']):>8}")
    print("  分档：")
    for r in rob["by_regime"]:
        tag = "确认" if r["conf"] else "失败"
        print(f"    {r['regime']:8}{tag} n={r['n']:>3} 17日 {f(r['from_entry_20']):>8}"
              f" 三日漂移 {f(r['drift3']):>8}")
    print(f"\nJSON -> {OUT.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
