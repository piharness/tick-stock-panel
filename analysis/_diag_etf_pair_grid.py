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


def event_reversion(x: pd.DataFrame, col: str, raw_col: str, scale_col: str,
                    thr: float = THR) -> dict:
    """|col| > thr 的首日入场，看 h 日后的回归。

    两个单位都报，**以 bp 为准**：
      rev_bp    —— 原始对数比的回归，单位 bp（可直接和成本比）
      rev_sigma —— 除以**事件当日**的 sd（固定分母）。若除以 h 日后的 sd，
                   波动率自身的均值回归会造出假的 σ 回归（已踩，绝对价格会假报 +0.20σ）
    两种样本：
      raw   —— 每个穿越段首日都算，按交易日聚合出 t（重叠窗口按 n/h 折算）
      clean —— 同票两次事件至少间隔 h 日
    """
    rows = []
    for sym, g in x.groupby("symbol"):
        g = g.dropna(subset=[col, raw_col, scale_col])
        s = g[col].to_numpy(float)
        if len(s) < MINP + max(HORIZONS) + 1:
            continue
        zr = g[raw_col].to_numpy(float)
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
                    dz = sign * (zr[i + h] - zr[i])
                    rows.append((dates[i], sym, int(sign), h, dz * 1e4,
                                 dz / sc[i], int(npeer[i]), float(s[i + h])))
    ev = pd.DataFrame(rows, columns=["date", "symbol", "sign", "h", "rev_bp",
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
        "relative_loo": ar1(loo, "zd"),
        "relative_incl_self": ar1(inc, "zd"),
        "absolute_price": ar1(loo, "lpd"),
    }
    res["P2_events"] = {
        "relative_loo": event_reversion(loo, "zn", "zd", "zsd"),
        "absolute_price": event_reversion(loo, "lpn", "lpd", "lpsd"),
        "relative_incl_self": event_reversion(inc, "zn", "zd", "zsd"),
    }
    res["peer_buckets"] = by_peer_bucket(loo, "zn", "zd", "zsd", h=20)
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
    print(f"{'序列':<22}{'rho':>9}{'HL(pooled)':>12}{'rho(median)':>13}{'HL(median)':>12}")
    names = {"relative_loo": "相对位移 留一法", "relative_incl_self": "相对位移 含自身",
             "absolute_price": "绝对价格（对照）"}
    for k, label in names.items():
        r = res["P1_ar1"][k]
        print(f"{label:<22}{r['rho_pooled']:>9.4f}{r['half_life_pooled']:>12.1f}"
              f"{r['rho_median']:>13.4f}{r['half_life_median']:>12.1f}")

    print(f"\n波动尺度：1σ(z) = {res['meta']['z_sd_bp_median']}bp，"
          f"1σ(绝对价) = {res['meta']['lp_sd_bp_median']}bp")

    print("\nP2  |z|>1.5 之后的条件回归（正 = 回归）")
    print(f"{'序列':<22}{'h':>3}{'rev(bp)':>10}{'rev(σ)':>9}{'t*':>8}{'t_clean':>9}{'n':>8}"
          f"{'低吸侧':>9}{'高抛侧':>9}{'持续率':>8}")
    for k, label in (("relative_loo", "相对位移 留一法"), ("relative_incl_self", "相对位移 含自身"),
                     ("absolute_price", "绝对价格（对照）")):
        for h in HORIZONS:
            r = res["P2_events"][k].get(f"h{h}")
            if not r:
                continue
            tc = r["t_clean"] if r["t_clean"] is not None else float("nan")
            print(f"{label if h == HORIZONS[0] else '':<22}{h:>3}{r['rev_bp']:>10.1f}"
                  f"{r['rev_sigma']:>9.3f}{r['t_approx']:>8.2f}{tc:>9.2f}{r['n_events']:>8}"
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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--step", type=int, default=0, choices=[0])
    ap.add_argument("--min-amt", type=float, default=0.0,
                    help="amt20 门槛（默认 0 = 全部已分类 ETF；5e7 是 F6 可交易档）")
    args = ap.parse_args()
    res = step0(args.min_amt)
    render(res)
    print(f"\n→ {OUT_JSON.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
