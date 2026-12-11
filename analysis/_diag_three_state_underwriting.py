"""三态机恐慌态「承保账」体检：并发度 + 赔付分位误差棒 + 簇到达破产概率。

回答三个此前只有叙述、没有数字的问题（`three-state-machine-spec.md` §4.2 / §5.3 T2 / T4）：

  1. 「六格不是六个独立下注，是一次下跌的六个切片」——**并发度到底多大**，
     且这个数字在把相关 >0.98 的近似重复载体去重后还剩多少。
  2. `一格 = 权益/6` 里的 `p10 ≈ −1.2%` 是**一个点**。用按事件簇重采样的 block bootstrap
     给出它的 90% 区间；若 `6 × 更差的那一端` 已经吃掉全部权益，则六格在统计上就是过度下注。
  3. 「还能承几次 −3%」在**簇到达**（不是日到达）下的答案。

口径与偏差（全部写进输出，不藏）：
  - 载体是**指数**（`data/index_daily_5y`，2021-01→2026-12，576 个），不是 ETF 净值。
    指数与 ETF 的差别是跟踪误差与费率，对「并发度」与「赔率左尾」不是主要误差项。
  - 波动分位给两套：`loose` = rolling(500, min_periods=250)（2022 年可用，但那是降级），
    `strict` = rolling(500, min_periods=500)（spec 原口径，代价是 2022 簇整段丢失）。
    两套都报，因为「p10 有多大」对这一项极敏感——这正是要暴露的东西。
  - 入场按 spec §3.2 的限价成交模型：次日限价 = 信号收盘 × 1.03，`low ≤ 限价` 才成交，
    成交价 `min(open, 限价)`；未成交即放弃（不追）。出场 = 成交后第 20 个交易日收盘。
    另给两种常见写法（无成交过滤 / 出场日从信号日数）做敏感性，见 `p10_caliber_sensitivity`。
  - 不计成本（双边 2bp）与分红；指数不含分红 ⇒ 收益略低，对「承保赔付」是保守方向。

输出 `data/_diag_three_state_underwriting.json` + 簇明细 CSV，不写生产数据。
"""
from __future__ import annotations

import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SRC = str(DATA / "index_daily_5y" / "symbol=*" / "part.parquet")
OUT = DATA / "_diag_three_state_underwriting.json"

DD_LO, DD_HI = -0.50, -0.35      # spec §1.2 恐慌态回撤带
VOL_Q = 0.66                      # 高波分位门
HOLD = 20                         # 20 日时间盒
CLUSTER_GAP = 20                  # 相邻事件间隔 ≤20 交易日归同簇
DEDUP_CORR = 0.98
SEED = 20261211


def load() -> pd.DataFrame:
    con = duckdb.connect(config={"threads": 8})
    df = con.execute(
        f"""select symbol, name, date, open, high, low, close
            from read_parquet('{SRC}') order by symbol, date"""
    ).df()
    con.close()
    df["date"] = pd.to_datetime(df["date"])
    return df


def dedupe(df: pd.DataFrame) -> tuple[list[str], dict]:
    """把日收益相关 > DEDUP_CORR 的近似重复载体合并成一条（保留历史最长者）。

    不做这一步，「同一天点亮 N 格」会被「中证医药 / 全指医药 / 300医药 / 深证医药 …」
    这类同一指数族的分身刷高——那是测量伪迹，不是并发。
    """
    pivot = df.pivot_table(index="date", columns="symbol", values="close")
    rets = pivot.pct_change().tail(250)
    corr = rets.corr(min_periods=120)
    order = df.groupby("symbol").size().sort_values(ascending=False).index.tolist()
    kept: list[str] = []
    merged: dict[str, str] = {}
    for s in order:
        if s not in corr.columns:
            kept.append(s)
            continue
        dup = None
        for k in kept:
            if k in corr.index and pd.notna(corr.loc[s, k]) and corr.loc[s, k] > DEDUP_CORR:
                dup = k
                break
        if dup is None:
            kept.append(s)
        else:
            merged[s] = dup
    return kept, merged


def build_env(df: pd.DataFrame) -> pd.DataFrame:
    hs = df[df["symbol"] == "000300.SH"][["date", "close"]].copy()
    if hs.empty:
        hs = df[df["symbol"] == "000001.SH"][["date", "close"]].copy()
    hs["ma60"] = hs["close"].rolling(60).mean()
    v = hs["close"].pct_change().rolling(20).std() * np.sqrt(252)
    hs["hs_volq"] = v.rolling(500, min_periods=250).rank(pct=True)
    hs["env_calm"] = (hs["close"] > hs["ma60"]) & (hs["hs_volq"] < 0.33)
    return hs[["date", "env_calm"]]


def features(g: pd.DataFrame, env: pd.DataFrame, minp: int) -> pd.DataFrame:
    c = g["close"]
    r = c.pct_change()
    g = g.copy()
    g["vol20"] = r.rolling(20).std() * np.sqrt(252)
    g["vol_q"] = g["vol20"].rolling(500, min_periods=minp).rank(pct=True)
    g["hi252"] = c.rolling(252, min_periods=200).max()
    g["dd"] = c / g["hi252"] - 1.0
    net = (c - c.shift(20)).abs()
    path = c.diff().abs().rolling(20).sum()
    g["er20"] = net / path.replace(0, np.nan)
    return g.merge(env, on="date", how="left")


def events(g: pd.DataFrame) -> pd.DataFrame:
    cond = (
        (g["dd"] >= DD_LO)
        & (g["dd"] <= DD_HI)
        & (g["vol_q"] > VOL_Q)
        & (g["env_calm"] != True)  # noqa: E712  —— 环境门：不在「60日线上方+低波」
    )
    state = cond.fillna(False).astype(int)
    entry = state.diff().fillna(0) == 1
    ev = g.loc[entry, ["symbol", "name", "date", "close", "dd", "vol_q", "er20"]].copy()
    ev["i"] = np.arange(len(g))[entry.values]
    return ev


def add_forward(df: pd.DataFrame, ev: pd.DataFrame) -> pd.DataFrame:
    """按 spec §3.2 的限价成交模型算 20 日收益；未成交即放弃。"""
    out = []
    for sym, g in df.groupby("symbol"):
        sub = ev[ev["symbol"] == sym]
        if sub.empty:
            continue
        g = g.reset_index(drop=True)
        close, op, lo = (g["close"].to_numpy(), g["open"].to_numpy(), g["low"].to_numpy())
        n = len(g)
        for _, e in sub.iterrows():
            i = int(e["i"])
            if i + 1 >= n or i + 1 + HOLD >= n or i + HOLD >= n:
                continue
            limit = close[i] * 1.03
            if lo[i + 1] > limit:          # 限价未触及 ⇒ 放弃
                continue
            fill = min(op[i + 1], limit)
            if fill <= 0:
                continue
            out.append({**e.to_dict(), "fill": fill,
                        "ret20": close[i + 1 + HOLD] / fill - 1.0,
                        "ret20_close_entry": close[i + HOLD] / close[i] - 1.0,
                        "ret20_fill_sigexit": close[i + HOLD] / fill - 1.0})
    return pd.DataFrame(out)


def clusterize(ev: pd.DataFrame) -> pd.DataFrame:
    """按交易日序号切簇：相邻事件间隔 ≤ CLUSTER_GAP 归同簇（跨载体也算）。"""
    if ev.empty:
        return ev
    ev = ev.sort_values("i").reset_index(drop=True)
    cid, last = [], -10**9
    for i in ev["i"]:
        if i - last > CLUSTER_GAP:
            cid.append((cid[-1] + 1) if cid else 0)
        else:
            cid.append(cid[-1])
        last = i
    ev["cluster"] = cid
    return ev


def books(ev: pd.DataFrame) -> dict[int, np.ndarray]:
    """每簇的「已成交账簿」：按时间顺序取**前 6 个不同载体**的 20 日收益。

    spec §4.2 的硬约束是最多 6 格，所以一簇里哪怕 144 个载体同时触发，
    实际能下的也只有 6 笔 —— 这个上限必须写进承保账，否则会把「可选载体多」
    误算成「下注多」。
    """
    out = {}
    for cid, g in ev.groupby("cluster"):
        seen, rets = set(), []
        for _, r in g.sort_values("i").iterrows():
            if r["symbol"] in seen:
                continue
            seen.add(r["symbol"])
            rets.append(r["ret20"])
            if len(rets) == 6:
                break
        out[int(cid)] = np.asarray(rets, dtype=float)
    return out


def days_to_six(ev: pd.DataFrame) -> list[dict]:
    rows = []
    for cid, g in ev.groupby("cluster"):
        g = g.sort_values("i")
        seen, sixth = set(), None
        for i, sym in zip(g["i"].to_numpy(), g["symbol"].to_numpy()):
            if sym in seen:
                continue
            seen.add(sym)
            if len(seen) == 6:
                sixth = i
                break
        rows.append({"cluster": int(cid), "t0": str(g["date"].min().date()),
                     "days_to_six": None if sixth is None else int(sixth - g["i"].min()),
                     "n_carrier": int(g["symbol"].nunique())})
    return rows


def p10_boot(ev: pd.DataFrame, n_boot: int = 4000, seed: int = SEED) -> dict:
    """按**簇**重采样（块 bootstrap）：保留簇内载体相关性，这是与「按日 resample」的关键差别。"""
    rng = np.random.default_rng(seed)
    clusters = [g["ret20"].to_numpy() for _, g in ev.groupby("cluster")]
    k = len(clusters)
    point = float(np.percentile(ev["ret20"], 10))
    stats = np.empty(n_boot)
    for b in range(n_boot):
        pick = rng.integers(0, k, k)
        stats[b] = np.percentile(np.concatenate([clusters[j] for j in pick]), 10)
    lo, hi = np.percentile(stats, [5, 95])
    return {"p10": point, "p10_ci90": [float(lo), float(hi)],
            "worst5": float(np.percentile(stats, 5)),
            "n_clusters": k, "n_events": int(len(ev))}


def ruin_sim(bk: dict[int, np.ndarray], gaps: np.ndarray, days: int = 244,
             n_paths: int = 20000, seed: int = SEED) -> dict:
    """簇到达 + 簇内**联合**赔付的 12 个月权益路径。

    - 到达：从经验簇间隔（交易日）有放回抽样。
    - 簇内：整本账簿一起抽（保留载体相关性），最多 6 格，一格 = 当前权益/6。
    - 不含国债利息与 β 漂移（两者为正）⇒ 破产概率是**保守上界**；
      但 N_eff 只有 10 个簇，所以这个小数字的含义是「不可估」，不是「很安全」。
    """
    rng = np.random.default_rng(seed)
    arrs = list(bk.values())
    ruin = mdd15 = 0
    mdd = np.empty(n_paths)
    for p in range(n_paths):
        eq, peak = 1.0, 1.0
        t = int(rng.integers(1, 30))
        while t < days:
            b = arrs[rng.integers(0, len(arrs))]
            eq += (eq / 6.0) * b.sum()
            peak = max(peak, eq)
            t += int(gaps[rng.integers(0, len(gaps))])
        mdd[p] = eq / peak - 1.0
        ruin += eq <= 0
        mdd15 += mdd[p] <= -0.15
    return {"p_ruin": ruin / n_paths, "p_dd15": mdd15 / n_paths,
            "mdd_median": float(np.median(mdd)), "mdd_p05": float(np.percentile(mdd, 5)),
            "n_intervals": int(len(gaps)), "n_books": len(arrs), "n_paths": n_paths}


def pipeline(df: pd.DataFrame, env: pd.DataFrame, kept: list[str], minp: int) -> dict:
    raw = []
    for _, g in df[df["symbol"].isin(kept)].groupby("symbol"):
        raw.append(events(features(g.reset_index(drop=True), env, minp)))
    ev = pd.concat(raw, ignore_index=True)
    ev_f = clusterize(add_forward(df[df["symbol"].isin(kept)], ev))
    bk = books(ev_f)

    per_cluster = ev_f.groupby("cluster").agg(
        n_carrier=("symbol", "nunique"), mean_ret=("ret20", "mean"), t0=("date", "min")
    ).reset_index()
    per_cluster["n_book"] = per_cluster["cluster"].map(lambda c: len(bk[int(c)]))
    per_cluster["book_sum"] = per_cluster["cluster"].map(lambda c: float(bk[int(c)].sum()))
    per_cluster["book_mean"] = per_cluster["cluster"].map(lambda c: float(bk[int(c)].mean()))
    # 一格 = 权益/6 ⇒ 6 格账簿的权益冲击 = Σr/6（满 6 格时恰等于平均收益）
    per_cluster["hit_pct_of_equity"] = per_cluster["book_sum"] / 6.0

    starts = ev_f.groupby("cluster")["i"].min().sort_values()
    gaps = np.clip(starts.diff().dropna().to_numpy().astype(int), 1, None)
    same_day = ev_f.groupby("date")["symbol"].nunique()
    boot = p10_boot(ev_f)
    years = (df["date"].max() - df["date"].min()).days / 365.25

    return {
        "min_periods": minp,
        "n_trigger": int(len(ev)),
        "n_filled": int(len(ev_f)),
        "n_clusters": int(ev_f["cluster"].nunique()),
        "n_clusters_per_year": float(ev_f["cluster"].nunique() / years),
        "per_event_ret20": {
            "median_bp": float(np.median(ev_f["ret20"]) * 1e4),
            "mean_bp": float(ev_f["ret20"].mean() * 1e4),
            "win_rate": float((ev_f["ret20"] > 0).mean()),
        },
        "concurrency_per_cluster": {
            "median": float(per_cluster["n_carrier"].median()),
            "p90": float(per_cluster["n_carrier"].quantile(0.9)),
            "max": int(per_cluster["n_carrier"].max()),
            "share_ge4": float((per_cluster["n_carrier"] >= 4).mean()),
        },
        "concurrency_same_day": {
            "max": int(same_day.max()),
            "median": float(same_day[same_day > 0].median()),
            "days_ge6": int((same_day >= 6).sum()),
            "share_days_ge6": float((same_day >= 6).mean()),
            "top": {str(k.date()): int(v) for k, v in
                    same_day.sort_values(ascending=False).head(8).items()},
        },
        "days_to_fill_six": {
            "median": float(np.median([r["days_to_six"] for r in days_to_six(ev_f)
                                       if r["days_to_six"] is not None]))
            if any(r["days_to_six"] is not None for r in days_to_six(ev_f)) else None,
            "by_cluster": days_to_six(ev_f),
        },
        "p10": boot,
        "cluster_level": {
            "book_mean_pct": {str(r["t0"].date()): round(float(r["book_mean"]) * 100, 2)
                              for _, r in per_cluster.iterrows()},
            "n_negative": int((per_cluster["book_mean"] < 0).sum()),
            "min_pct": float(per_cluster["book_mean"].min() * 100),
            "median_pct": float(per_cluster["book_mean"].median() * 100),
        },
        "p10_caliber_sensitivity": {
            "fill_entry_exit_from_fill(基准)": float(np.percentile(ev_f["ret20"], 10)),
            "fill_entry_exit_from_signal": float(np.percentile(ev_f["ret20_fill_sigexit"], 10)),
            "close_entry_no_fill_filter": float(np.percentile(ev_f["ret20_close_entry"], 10)),
            "median_三口径": [float(np.median(ev_f[c])) for c in
                             ("ret20", "ret20_fill_sigexit", "ret20_close_entry")],
        },
        "insurance_account": {
            "one_slot_pct_equity": 100 / 6,
            "spec_rule_of_thumb_p10": -0.012,
            "measured_p10": float(boot["p10"]),
            "ratio_measured_over_spec": float(boot["p10"] / -0.012),
            "full_six_p10_hit_pct": float(boot["p10"] * 100),
            "full_six_worst5_hit_pct": float(boot["worst5"] * 100),
            "worst_book_hit_pct": float(per_cluster["hit_pct_of_equity"].min() * 100),
            "worst_book_at": str(per_cluster.loc[
                per_cluster["hit_pct_of_equity"].idxmin(), "t0"].date()),
            "mean_book_hit_pct": float(per_cluster["hit_pct_of_equity"].mean() * 100),
            "intervals_left_at_p10": float(1.0 / (6 * max(1e-9, -boot["p10"])))
            if boot["p10"] < 0 else None,
        },
        "ruin": ruin_sim(bk, gaps),
        "_per_cluster": per_cluster,
    }


def main() -> None:
    df = load()
    env = build_env(df)
    kept, merged = dedupe(df)
    print(f"[dedupe] {df['symbol'].nunique()} → {len(kept)}（合并 {len(merged)} 个近似重复）",
          flush=True)

    loose = pipeline(df, env, kept, minp=250)
    strict = pipeline(df, env, kept, minp=500)
    print("[done] loose/strict 两套口径均已跑完", flush=True)

    per_cluster = loose["_per_cluster"]
    per_cluster.to_csv(DATA / "_diag_three_state_underwriting_clusters.csv", index=False)

    out = {
        "window": [str(df["date"].min().date()), str(df["date"].max().date())],
        "n_symbol_raw": int(df["symbol"].nunique()),
        "n_symbol_dedup": len(kept),
        "loose_250d": {k: v for k, v in loose.items() if k != "_per_cluster"},
        "strict_500d": {k: v for k, v in strict.items() if k != "_per_cluster"},
        "spec_anchor_reference": {"p10": -0.0123, "median": 0.0867,
                                  "source": "industry-etf-asymmetry.md §检验2（13 个月两簇 ETF）"},
        "n_eff_warning": "loose 也只有 10 个事件簇 ⇒ N_eff≈10；破产概率的点估计不可作结论，"
                         "只能作「下限口径下的记账」。",
        "caveats": [
            "载体是指数不是 ETF；不计成本与分红",
            "出场为第 20 交易日收盘，未模拟开盘跳空与涨跌停",
            "strict 口径下 2022 簇整段丢失（数据起点 2021-01，不足 500 日）",
        ],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    for name, blk in (("loose", loose), ("strict", strict)):
        print(f"--- {name} ---", flush=True)
        print(json.dumps({k: v for k, v in blk.items()
                          if k in ("n_trigger", "n_clusters", "n_clusters_per_year",
                                   "per_event_ret20", "concurrency_same_day",
                                   "p10", "insurance_account")},
                         ensure_ascii=False, indent=1, default=str), flush=True)


if __name__ == "__main__":
    main()
