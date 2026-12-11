"""ER20 persistence: is the "oscillation vs trend" regime knowable ex-ante?

Question that decides whether regime-gated mean-reversion (倒T) is executable:
  today's Kaufman efficiency ratio ER20_t -- does it predict the NEXT 20d window
  (ER20_{t+20} and the round-trip supply / 倒T harvest), or is it pure backward-looking?

ER20 = |close_t - close_{t-20}| / sum_{i=t-19..t} |r_i|   (0 = pure oscillation, 1 = pure trend)

Metrics per carrier (2002- via sina index daily, close only):
  1. persistence: spearman corr(ER20_t, ER20_{t+20})   (non-overlap, stride 20)
  2. transition: P(ER20_{t+20} stays < 0.25 | ER20_t < 0.25)  vs unconditional
  3. round-trip supply conditional on ER20_t quintile:
       zigzag(±1.5%) round-trips in next 20d  (proxy for "impatience premium" supply)
  4. 倒T per-trade mean conditional on ER20_t quintile:
       sell when close rebounds >= s from its trailing 10d low, buy back when it
       falls back to sell*(1-k); else mark at day 20. (daily approx, consistent
       with regime-analog-20261211.md sec 7.4)

Output: data/.scratch/analog/er20_persistence.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd


def spearmanr(a: np.ndarray, b: np.ndarray):
    ra = pd.Series(a).rank().values
    rb = pd.Series(b).rank().values
    if np.std(ra) == 0 or np.std(rb) == 0:
        return np.nan, np.nan
    r = float(np.corrcoef(ra, rb)[0, 1])
    n = len(ra)
    t = r * np.sqrt((n - 2) / (1 - r * r)) if abs(r) < 1 else np.inf
    return r, float(t)

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "analog" / "er20_persistence.json"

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
S = 0.015   # 倒T rebound threshold
K = 0.010   # buy-back pullback
H = 20      # horizon


def er(close: np.ndarray, w: int = 20) -> np.ndarray:
    r = np.diff(close)
    net = np.abs(close[w:] - close[:-w])
    denom = np.array([np.abs(r[i - w + 1 : i + 1]).sum() for i in range(w - 1, len(r))])
    with np.errstate(divide="ignore", invalid="ignore"):
        e = net / np.where(denom == 0, np.nan, denom)
    return e  # aligned to index w..len-1


def round_trips(close: np.ndarray, s: float, h: int) -> np.ndarray:
    """zigzag round-trips in each trailing window; returns per-end-index count."""
    out = np.full(len(close), np.nan)
    for t in range(h, len(close)):
        seg = close[t - h + 1 : t + 1]
        trips, last_hi = 0, False
        pivot = seg[0]
        ext = None
        for p in seg[1:]:
            if ext is None:
                if p >= pivot * (1 + s):
                    ext, last_hi = p, True
                elif p <= pivot * (1 - s):
                    ext, last_hi = p, False
            elif last_hi:
                if p > ext:
                    ext = p
                elif p <= ext * (1 - s):
                    trips += 1
                    ext, last_hi = p, False
            else:
                if p < ext:
                    ext = p
                elif p >= ext * (1 + s):
                    trips += 1
                    ext, last_hi = p, True
        out[t] = trips
    return out


def inv_t_trade(close: np.ndarray, s: float, k: float, h: int, cost: float) -> np.ndarray:
    """倒T per-trade mean: entry every h days (non-overlap). Returns per-entry result."""
    res = []
    for i in range(h, len(close) - h, h):
        lo = close[i - 10 : i].min()
        # look for first day within horizon where close rebounds >= s from 10d low
        done = False
        for j in range(i, min(i + h, len(close))):
            if close[j] >= lo * (1 + s):
                sell = close[j]
                # buy back when falls to sell*(1-k)
                for m in range(j + 1, min(j + h, len(close))):
                    if close[m] <= sell * (1 - k):
                        res.append((sell - close[m]) / sell - cost)
                        done = True
                        break
                if not done:
                    res.append((sell - close[min(j + h, len(close)) - 1]) / sell - cost)
                done = True
                break
        if not done:
            # never rebounded: mark at horizon
            res.append(close[min(i + h, len(close)) - 1] / close[i] - 1 - cost)
    return np.array(res)


def load(sym: str) -> np.ndarray:
    df = pd.read_parquet(IDX / f"{sym}.parquet")
    df = df.sort_values("date").reset_index(drop=True)
    return df["close"].values


def main() -> None:
    results = {}
    for sym, name in CARRIERS.items():
        c = load(sym)
        e = er(c)                    # length L-20, e[k] at close index 20+k
        trips = round_trips(c, S, H)  # length L, valid at close index >=20
        L = len(c)
        # padded, indexed by close index directly
        er_pad = np.full(L, np.nan)
        er_pad[20:] = e
        valid = np.isfinite(er_pad) & np.isfinite(trips)  # close idx >= 20
        ee = er_pad[valid]
        trips_al = trips[valid]
        close_idx = np.flatnonzero(valid)  # maps ee position -> close index
        n = len(ee)
        # persistence, non-overlap stride 20 (ee positions)
        idx = np.arange(0, n - H, H)
        a = ee[idx]
        b = ee[idx + H]
        mask = np.isfinite(a) & np.isfinite(b)
        rho, pv = spearmanr(a[mask], b[mask]) if mask.sum() > 5 else (np.nan, np.nan)
        # transition: stay < 0.25
        low_now = ee[:-H] < 0.25
        low_nxt = ee[H:] < 0.25
        p_stay = low_nxt[low_now].mean() if low_now.sum() else np.nan
        p_uncond = low_nxt.mean()
        # quintile buckets of ER20
        q = pd.qcut(ee, 5, labels=False, duplicates="drop")
        quint = {}
        for qi in range(5):
            m = (q == qi)
            sub_trips = trips_al[m]
            sub_e_nxt = ee[H:][m[:-H]] if len(m) > H else np.array([])
            # 倒T conditional: per-entry array by quintile (entry at close index ci)
            entries = []
            for pos in np.flatnonzero(m):
                ci = int(close_idx[pos])
                if ci + H >= L:
                    continue
                lo = c[ci - 10 : ci].min()
                done = False
                for j in range(ci, ci + H):
                    if c[j] >= lo * (1 + S):
                        sell = c[j]
                        for mm in range(j + 1, j + H):
                            if c[mm] <= sell * (1 - K):
                                entries.append((sell - c[mm]) / sell - 0.0002)
                                done = True
                                break
                        if not done:
                            entries.append((sell - c[min(j + H, L) - 1]) / sell - 0.0002)
                        done = True
                        break
                if not done:
                    entries.append(0.0)  # no rebound -> no 倒T trade (P&L=0, beta kept)
            entries = np.array(entries)
            quint[qi] = {
                "n": int(m.sum()),
                "er_med": float(np.median(ee[m])),
                "trips_med": float(np.median(sub_trips)),
                "er_nxt_med": float(np.median(sub_e_nxt)) if len(sub_e_nxt) else np.nan,
                "invT_n": int(len(entries)),
                "invT_mean": float(entries.mean()) if len(entries) else np.nan,
                "invT_win": float((entries > 0).mean()) if len(entries) else np.nan,
            }
        results[name] = {
            "n": int(n),
            "er_persist_rho": float(rho),
            "er_persist_p": float(pv),
            "p_stay_lt25": float(p_stay),
            "p_uncond_lt25": float(p_uncond),
            "quintiles": quint,
        }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"{'carrier':10s} {'rho':>6s} {'p':>6s} {'p_stay':>7s} {'p_uncond':>8s}  "
          f"quintile invT_mean (Q0..Q4)")
    for name, v in results.items():
        qm = [f"{v['quintiles'][i]['invT_mean']:+.2%}" for i in range(5)]
        print(f"{name:10s} {v['er_persist_rho']:6.2f} {v['er_persist_p']:6.2f} "
              f"{v['p_stay_lt25']:7.1%} {v['p_uncond_lt25']:8.1%}  {' '.join(qm)}")


if __name__ == "__main__":
    main()
