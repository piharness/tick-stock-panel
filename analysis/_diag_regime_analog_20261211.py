"""Regime analog + conditional-bucket study for 2026-12-11.

Question: the "T harvest" (limited-inventory market making) identity is
    E[trade] = p * spread - (1-p) * tail
so its sign is set by the regime, not by parameters. Which historical environments
look like 2026-12-11, and what did the mechanism actually earn there?

Method
  A. State fingerprint (8 dims) on 沪深300 (sina, 2002-) + 全市场 breadth (2005-):
       dd250, px_ma60, px_ma250, mom20, mom60, vol_pct(750d), vol_ratio, breadth(5d)
  B. 12 nearest neighbours (robust z, 1y embargo, 90d separation) -> illustration only.
  C. Conditional buckets on the full history -> the actual evidence.
     Bucket = dd250 in [-30%,-12%] & px_ma60 < 0 & vol_pct > 0.6, i.e. "mid-downtrend,
     elevated vol". Report forward 20/60d, and the T-mechanism with non-overlap sampling
     (stride = horizon) so n is not inflated by overlapping windows.
  D. Carrier panel as of the last ETF bar: price, 20d amplitude, clearance, tail.

Output: data/.scratch/analog/analog_20261211.json
"""
from __future__ import annotations

import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "analog" / "analog_20261211.json"
COST = 0.0002
H = 20

BENCH = "000300.SH"
CARRIERS = {
    "000300.SH": "沪深300",
    "000905.SH": "中证500",
    "000852.SH": "中证1000",
    "399006.SZ": "创业板",
    "000688.SH": "科创50",
    "000819.SH": "有色",
    "399998.SZ": "煤炭",
    "000932.SH": "消费",
}
FEATS = ["dd250", "px_ma60", "px_ma250", "mom20", "mom60", "vol_pct", "vol_ratio", "breadth"]


def load_index(sym: str) -> pd.DataFrame:
    df = pd.read_parquet(IDX / f"{sym}.parquet")
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values("date").reset_index(drop=True)


def breadth_series() -> pd.DataFrame:
    cache = ROOT / "data" / ".scratch" / "analog" / "breadth.parquet"
    if cache.exists():
        d = pd.read_parquet(cache)
        d["date"] = pd.to_datetime(d["date"])
        return d
    con = duckdb.connect()
    d = con.execute(
        """
        select date,
               avg(case when close > ma20 then 1.0 else 0.0 end) as breadth_raw,
               median(change_pct) as med_ret,
               quantile_cont(change_pct,0.75)-quantile_cont(change_pct,0.25) as iqr_ret,
               count(*) as n
        from read_parquet('data/kline_daily_enriched/date=*/part.parquet')
        where ma20 is not null and change_pct is not null
        group by 1 order by 1
        """
    ).df()
    d["date"] = pd.to_datetime(d["date"])
    d.to_parquet(cache, index=False)
    return d


def features(px: pd.DataFrame) -> pd.DataFrame:
    d = px.copy()
    r = d["close"].pct_change()
    d["dd250"] = d["close"] / d["close"].rolling(250, min_periods=120).max() - 1
    d["px_ma60"] = d["close"] / d["close"].rolling(60).mean() - 1
    d["px_ma250"] = d["close"] / d["close"].rolling(250).mean() - 1
    d["mom20"] = d["close"] / d["close"].shift(20) - 1
    d["mom60"] = d["close"] / d["close"].shift(60) - 1
    d["vol20"] = r.rolling(20).std() * np.sqrt(252)
    d["vol250"] = r.rolling(250).std() * np.sqrt(252)
    d["vol_ratio"] = d["vol20"] / d["vol250"] - 1
    d["vol_pct"] = d["vol20"].rolling(750, min_periods=250).rank(pct=True)
    d["ret"] = r
    return d


def robust_z(s: pd.Series) -> pd.Series:
    iqr = float(s.quantile(0.75) - s.quantile(0.25))
    scale = iqr / 1.349 if iqr else 1e-9
    return ((s - s.median()) / scale).clip(-4, 4)


def t_stats(close: np.ndarray, high: np.ndarray, tgt: float, mask: np.ndarray, stride: int) -> dict:
    """Entries where mask; sample every `stride` entries to curb overlap."""
    idx = np.flatnonzero(mask)
    if len(idx) == 0:
        return {"n": 0}
    idx = idx[::stride]
    rs, tail, days = [], [], []
    for i in idx:
        if i + H >= len(close):
            continue
        b = close[i]
        hit = None
        for j in range(i + 1, i + H + 1):
            if high[j] >= b * (1 + tgt):
                hit = j - i
                break
        if hit is None:
            r = close[i + H] / b - 1 - COST
            tail.append(r)
        else:
            r = tgt - COST
            days.append(hit)
        rs.append(r)
    a = np.array(rs)
    return {
        "n": int(len(a)),
        "clear": float(len(days) / len(a)) if len(a) else float("nan"),
        "mean": float(a.mean()) if len(a) else float("nan"),
        "tail_mean": float(np.mean(tail)) if tail else float("nan"),
        "worst": float(a.min()) if len(a) else float("nan"),
        "days_med": float(np.median(days)) if days else float("nan"),
    }


def fwd_stats(close: np.ndarray, mask: np.ndarray, horizon: int) -> dict:
    idx = np.flatnonzero(mask)
    idx = idx[::horizon]
    idx = idx[idx + horizon < len(close)]
    if len(idx) == 0:
        return {"n": 0}
    fwd = np.array([close[i + horizon] / close[i] - 1 for i in idx])
    return {
        "n": int(len(fwd)),
        "mean": float(fwd.mean()),
        "median": float(np.median(fwd)),
        "p25": float(np.percentile(fwd, 25)),
        "p75": float(np.percentile(fwd, 75)),
        "pos_share": float((fwd > 0).mean()),
    }


def mdd_stats(close: np.ndarray, mask: np.ndarray, horizon: int) -> dict:
    idx = np.flatnonzero(mask)
    idx = idx[::horizon]
    idx = idx[idx + horizon < len(close)]
    if len(idx) == 0:
        return {"n": 0}
    dd = np.array([close[i : i + horizon].min() / close[i] - 1 for i in idx])
    return {"n": int(len(dd)), "median": float(np.median(dd)), "p10": float(np.percentile(dd, 10))}


def main() -> None:
    bench = features(load_index(BENCH))
    br = breadth_series()
    bench = bench.merge(br[["date", "breadth_raw", "med_ret", "iqr_ret"]], on="date", how="left")
    bench["breadth"] = bench["breadth_raw"].rolling(5, min_periods=1).mean()
    bench = bench.dropna(subset=FEATS).reset_index(drop=True)

    last = bench.iloc[-1]
    anchor_z = bench[FEATS].apply(robust_z).iloc[-1]

    # --- B. nearest neighbours
    z = bench[FEATS].apply(robust_z)
    dist = np.sqrt(((z - anchor_z) ** 2).sum(axis=1))
    cand = dist[bench["date"] <= last["date"] - pd.Timedelta(days=365)].sort_values()
    picked: list[int] = []
    for idx in cand.index:
        if all(abs(bench.loc[idx, "date"] - bench.loc[j, "date"]).days >= 90 for j in picked):
            picked.append(idx)
        if len(picked) >= 12:
            break

    c = bench["close"].values
    h = bench["high"].values
    analogs = []
    for idx in picked:
        pos = int(idx)
        row = {
            "date": str(bench.loc[idx, "date"].date()),
            "dist": round(float(dist[idx]), 3),
            **{k: round(float(bench.loc[idx, k]), 4) for k in FEATS},
        }
        for hz in (20, 60):
            row[f"fwd{hz}"] = float(c[pos + hz] / c[pos] - 1) if pos + hz < len(c) else None
        row["mdd60"] = float(c[pos : pos + 60].min() / c[pos] - 1) if pos + 60 < len(c) else None
        for tgt in (0.012, 0.015):
            mask = np.zeros(len(c), bool)
            mask[pos] = True
            row[f"t{int(tgt * 1000)}"] = t_stats(c, h, tgt, mask, 1)
        analogs.append(row)

    # --- C. conditional buckets
    state = (
        bench["dd250"].between(-0.32, -0.12)
        & (bench["px_ma60"] < 0)
        & (bench["vol_pct"] > 0.60)
    )
    state_deep = state & (bench["breadth"] < 0.45)
    buckets = {}
    for name, m in (("mid_downtrend_highvol", state), ("+weak_breadth", state_deep)):
        m = m.fillna(False).values
        buckets[name] = {
            "days": int(m.sum()),
            "fwd20": fwd_stats(c, m, 20),
            "fwd60": fwd_stats(c, m, 60),
            "mdd60": mdd_stats(c, m, 60),
            "t12": t_stats(c, h, 0.012, m, H),
            "t15": t_stats(c, h, 0.015, m, H),
            "t12_dip1": t_stats(c, h, 0.012, m & (bench["ret"].values <= -0.01), H),
        }

    # per-carrier inside the bucket
    carrier_pool = {}
    for sym, name in CARRIERS.items():
        try:
            px = load_index(sym)
        except FileNotFoundError:
            continue
        m = bench[["date"]].merge(px[["date", "close", "high"]], on="date", how="left")
        cc, hh = m["close"].values, m["high"].values
        ok = ~np.isnan(cc)
        for tgt in (0.012,):
            carrier_pool[name] = {
                "t12": t_stats(np.nan_to_num(cc), np.nan_to_num(hh), tgt, ok & state_deep, H),
                "t12_all": t_stats(np.nan_to_num(cc), np.nan_to_num(hh), tgt, ok & state, H),
                "fwd20": fwd_stats(np.nan_to_num(cc), ok & state_deep, 20),
                "first": str(px["date"].min().date()),
            }

    payload = {
        "anchor": {
            "date": str(last["date"].date()),
            "close": float(last["close"]),
            **{k: float(last[k]) for k in FEATS},
            "z": {k: float(anchor_z[k]) for k in FEATS},
        },
        "analogs": analogs,
        "buckets": buckets,
        "carriers": carrier_pool,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    a = payload["anchor"]
    print(f"ANCHOR {a['date']} close={a['close']:.1f}")
    for k in FEATS:
        print(f"  {k:10s} {a[k]:+.3f}   z={a['z'][k]:+.2f}")
    print("\nneighbours:")
    for r in analogs:
        print(
            f"  {r['date']} d={r['dist']:.2f} dd250={r['dd250']:+.1%} volpct={r['vol_pct']:.2f} "
            f"br={r['breadth']:.2f} fwd20={r['fwd20']:+.1%} fwd60={r['fwd60']:+.1%} "
            f"mdd60={r['mdd60']:+.1%} t12={r['t12']['mean']:+.2%} clear={r['t12']['clear']:.2f}"
        )
    print("\nbuckets:")
    for k, v in buckets.items():
        print(
            f"  {k:24s} days={v['days']:5d} fwd20 med={v['fwd20']['median']:+.1%} "
            f"pos={v['fwd20']['pos_share']:.0%} fwd60 med={v['fwd60']['median']:+.1%} "
            f"mdd60 med={v['mdd60']['median']:+.1%} | t12 n={v['t12']['n']} "
            f"clear={v['t12']['clear']:.2f} mean={v['t12']['mean']:+.2%} tail={v['t12']['tail_mean']:+.2%}"
        )
    print("\ncarriers:")
    for k, v in carrier_pool.items():
        print(
            f"  {k:8s} (from {v['first']}) n={v['t12']['n']:3d} clear={v['t12']['clear']:.2f} "
            f"mean={v['t12']['mean']:+.2%} tail={v['t12']['tail_mean']:+.2%} "
            f"fwd20med={v['fwd20']['median']:+.1%}"
        )


if __name__ == "__main__":
    main()
