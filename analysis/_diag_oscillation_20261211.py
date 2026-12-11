"""Is the ETF actually oscillating, or is it trending down?

The user's thesis is a statement about PATH SHAPE, not about drift:
  "after November's decline it will not fall consecutively again before the bull market;
   oscillation is the main theme; even if trapped, reverse-T can unwind."

So the right statistics are shape statistics, not expectancy:
  * zigzag swings at threshold theta = how many round-trip opportunities per 20 days
  * efficiency ratio ER = |net move| / sum|daily moves|   (0 = pure chop, 1 = one-way)
  * max consecutive down days
and then the rescue arithmetic: trapped at -X%, how many months of reverse-T to unwind.
"""
from __future__ import annotations
import json
from pathlib import Path
import duckdb, numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "analog" / "oscillation_20261211.json"
THETA = 0.012

CARRIERS = {"512400.SH":"有色","515220.SH":"煤炭","510300.SH":"沪深300","510500.SH":"中证500",
            "159915.SZ":"创业板","588000.SH":"科创50","515450.SH":"红利低波","512200.SH":"地产",
            "159819.SZ":"计算机","513310.SH":"中韩半导体"}

def zigzag(c: np.ndarray, theta: float) -> list[tuple[int, int]]:
    """Standard zigzag: a direction only flips after a theta retracement from the extreme."""
    if len(c) == 0:
        return []
    piv = []
    ext_i, ext = 0, c[0]
    d = 0
    for i in range(1, len(c)):
        if d >= 0:
            if c[i] > ext:
                ext_i, ext = i, c[i]
            elif c[i] <= ext * (1 - theta):
                piv.append((ext_i, 1))
                d, ext_i, ext = -1, i, c[i]
        if d < 0:
            if c[i] < ext:
                ext_i, ext = i, c[i]
            elif c[i] >= ext * (1 + theta):
                piv.append((ext_i, -1))
                d, ext_i, ext = 1, i, c[i]
    return piv

def swings_per_20(c: np.ndarray, theta: float = THETA) -> np.ndarray:
    """Rolling count of zigzag pivots inside each 20-day window, normalised to 'round trips'."""
    piv = zigzag(c, theta)
    out = np.full(len(c), np.nan)
    idx = np.array([p[0] for p in piv]) if piv else np.array([], int)
    for i in range(20, len(c)):
        k = np.sum((idx > i - 20) & (idx <= i))
        out[i] = k / 2.0          # a swing high + a swing low = one round trip
    return out

def er(c: np.ndarray, w: int = 20) -> np.ndarray:
    d = np.abs(np.diff(c, prepend=c[0]))
    s = pd.Series(d).rolling(w).sum().values
    net = np.abs(c - np.roll(c, w))
    out = np.where(s > 0, net / s, np.nan)
    out[:w] = np.nan
    return out

def consec_down(c: np.ndarray) -> int:
    r = np.diff(c)
    best = cur = 0
    for x in r:
        cur = cur + 1 if x < 0 else 0
        best = max(best, cur)
    return best

def main():
    con = duckdb.connect()
    e = "read_parquet('data/kline_etf_enriched/date=*/part.parquet', union_by_name=true)"
    etf = con.execute(f"select symbol,date,close from {e} where symbol in {tuple(CARRIERS)} order by symbol,date").df()
    etf["date"] = pd.to_datetime(etf["date"])
    res = {"carriers": {}, "index": {}}

    print("== Nov-Dec 2026 path (real ETFs) ==")
    print(f"{'carrier':10s} {'peak':>10s} {'trough':>10s} {'decline':>8s} {'days':>5s} {'maxDown':>7s} {'swings/20d':>10s} {'ER20':>6s} {'bounces>=1.2%':>13s}")
    for sym, name in CARRIERS.items():
        g = etf[etf.symbol == sym].reset_index(drop=True)
        if g.empty: continue
        seg = g[g.date >= "2026-10-15"].reset_index(drop=True)
        if len(seg) < 15: continue
        c = seg["close"].values
        peak_i = int(np.argmax(c[: min(30, len(c))]))
        trough_i = int(np.argmin(c[peak_i:])) + peak_i
        sw = swings_per_20(c)
        e20 = er(c)
        r = np.diff(c) / c[:-1]
        bounces = int(np.sum(r >= THETA))
        res["carriers"][name] = {
            "peak": str(seg.date[peak_i].date()), "trough": str(seg.date[trough_i].date()),
            "decline": float(c[trough_i] / c[peak_i] - 1), "days": int(trough_i - peak_i),
            "max_consec_down": consec_down(c), "swings20": float(np.nanmean(sw[-10:])),
            "er20": float(np.nanmean(e20[-10:])), "bounces": bounces, "n": len(c),
            "now_vs_trough": float(c[-1] / c[trough_i] - 1),
        }
        x = res["carriers"][name]
        print(f"{name:10s} {x['peak']:>10s} {x['trough']:>10s} {x['decline']:+8.1%} {x['days']:5d} "
              f"{x['max_consec_down']:7d} {x['swings20']:10.2f} {x['er20']:6.2f} {bounces:13d}")

    # ---- long-history conditional: after a -5% month, what does the next quarter look like?
    print("\n== long history: after a month <= -5%, next 20d/60d shape ==")
    for sym, name in {"000300.SH":"沪深300","000819.SH":"有色","399998.SZ":"煤炭","399006.SZ":"创业板"}.items():
        p = pd.read_parquet(IDX / f"{sym}.parquet"); p["date"] = pd.to_datetime(p["date"])
        p = p.sort_values("date").reset_index(drop=True)
        c = p["close"].values
        m = pd.Series(c, index=p["date"]).resample("ME").last()
        mret = m.pct_change()
        cond = []
        for i in range(1, len(m) - 3):
            if mret.iloc[i] <= -0.05:
                t0 = m.index[i]
                sub = p[p.date > t0].reset_index(drop=True)
                if len(sub) < 60: continue
                seg = sub["close"].values[:60]
                cond.append({
                    "date": str(t0.date()),
                    "fwd20": seg[19] / seg[0] - 1, "fwd60": seg[59] / seg[0] - 1,
                    "er20": float(er(seg)[25]), "sw20": float(swings_per_20(seg)[25]),
                    "maxdd": float(seg.min() / seg[0] - 1),
                })
        if not cond: continue
        df = pd.DataFrame(cond)
        res["index"][name] = {"n": len(df), **{k: float(df[k].median()) for k in
                              ("fwd20","fwd60","er20","sw20","maxdd")},
                              "pos60": float((df.fwd60 > 0).mean()),
                              "fwd60_p25": float(df.fwd60.quantile(.25)),
                              "fwd60_p75": float(df.fwd60.quantile(.75))}
        x = res["index"][name]
        print(f"{name:8s} n={x['n']:3d} fwd20中位={x['fwd20']:+.1%} fwd60中位={x['fwd60']:+.1%} "
              f"[{x['fwd60_p25']:+.1%},{x['fwd60_p75']:+.1%}] 正={x['pos60']:.0%} "
              f"ER20={x['er20']:.2f} 往返/20d={x['sw20']:.2f} 期间最深={x['maxdd']:+.1%}")

    # ---- overall opportunity rate on the long index history
    print("\n== opportunity rate: zigzag round trips per 20 days (long history) ==")
    for sym, name in {"000300.SH":"沪深300","000819.SH":"有色","399998.SZ":"煤炭","399006.SZ":"创业板"}.items():
        p2 = pd.read_parquet(IDX / f"{sym}.parquet"); p2 = p2.sort_values("date")
        c2 = p2["close"].values
        sw = swings_per_20(c2)
        ok = ~np.isnan(sw)
        print(f"  {name:8s} median={np.nanmedian(sw):.2f}  p25={np.nanpercentile(sw[ok],25):.2f}  "
              f"p75={np.nanpercentile(sw[ok],75):.2f}  share<1={np.nanmean(sw[ok]<1):.0%}")
        res["index"].setdefault(name, {})["sw_median"] = float(np.nanmedian(sw))

    # ---- rescue arithmetic
    print("\n== reverse-T rescue: round trips needed to unwind a trapped position ==")
    print(f"{'浮亏':>6s} " + " ".join(f"s={s:.1%}" for s in (0.010,0.015,0.020)))
    rescue = {}
    for dd in (0.05,0.10,0.15,0.20,0.30):
        row = {}
        for s in (0.010,0.015,0.020):
            n = dd / (s * (1 - dd)) if s else np.nan
            row[f"{s:.3f}"] = float(n)
        rescue[f"{dd:.2f}"] = row
        print(f"{dd:6.0%} " + " ".join(f"{row[f'{s:.3f}']:7.1f}" for s in (0.010,0.015,0.020)))
    res["rescue"] = rescue

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nwrote", OUT)

if __name__ == "__main__":
    main()
