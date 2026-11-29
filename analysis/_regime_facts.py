"""把页面要冻结的结构读数算成一份 JSON（只读，不改任何东西）。

输出 analysis/_regime_facts.json。页面 data.ts 的数字必须来自这里，
不在这里手抄第二份。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import _regime_reversal_eval as ev  # noqa: E402

OUT = Path(__file__).with_name("_regime_facts.json")


def desc(x: pd.Series, key: str) -> dict:
    x = x.dropna()
    return {
        f"{key}_n": int(x.size),
        f"{key}_mean": round(float(x.mean()) * 100, 2),
        f"{key}_median": round(float(x.median()) * 100, 2),
        f"{key}_hit": round(float((x > 0).mean()) * 100, 1),
    }


def perm_p(a: np.ndarray, b: np.ndarray, n: int = 20000) -> float:
    rng = np.random.default_rng(20261129)
    obs = abs(a.mean() - b.mean())
    pool = np.r_[a, b]
    k = len(a)
    c = 0
    for _ in range(n):
        rng.shuffle(pool)
        c += abs(pool[:k].mean() - pool[k:].mean()) >= obs
    return round(c / n, 3)


def main() -> int:
    p, idx = ev.load_panel(), ev.load_index()
    prm = ev.Params()
    sh = ev.shocks(p, prm)
    n = len(p)
    e = p["ew_index"].values
    for h in (5, 20, 60):
        p[f"f{h}"] = p["ew_index"].shift(-h) / p["ew_index"] - 1
    mdd = np.full(n, np.nan)
    for i in range(n - 20):
        seg = e[i:i + 21]
        peak = np.maximum.accumulate(seg)
        mdd[i] = np.min(seg / peak - 1)
    p["mdd20"] = mdd

    # 冲击事件（10 日内去重）
    idxs = np.where(sh.values)[0]
    keep, last = [], -99
    for i in idxs:
        if i - last > 10:
            keep.append(i)
            last = i
    ev_df = p.iloc[keep].copy()
    ev_df["regime"] = p.iloc[keep]["regime"].values

    out: dict = {"as_of": str(p.index[-1].date()), "n_shocks": int(len(ev_df))}

    # 涨停潮
    lu = p[p["limit_up"] >= 300]
    out["lu300"] = {**desc(lu["f20"], "f20"), **desc(lu["f60"], "f60"),
                    "n": int(len(lu)), "mdd20_median": round(float(lu["mdd20"].median()) * 100, 2)}

    # 按冲击前广度分档
    rows = []
    for g in ("washout", "repair", "trend"):
        s = ev_df[ev_df["regime"] == g]
        rows.append({"regime": g, "n": int(len(s)),
                     **desc(s["f20"], "f20"), **desc(s["f60"], "f60"),
                     "mdd20_median": round(float(s["mdd20"].median()) * 100, 2)})
    out["shock_regime"] = rows
    out["shock_all"] = {**desc(ev_df["f20"], "f20"), **desc(ev_df["f60"], "f60"),
                        "n": int(len(ev_df)), "mdd20_median": round(float(ev_df["mdd20"].median()) * 100, 2)}

    # 三日确认
    conf = []
    for i in keep:
        if i + prm.confirm_days >= n:
            continue
        ok, detail = ev.confirm(p, i, prm)
        conf.append({"i": i, "conf": ok, "f20": p.iloc[i]["f20"], "f60": p.iloc[i]["f60"]})
    cd = pd.DataFrame(conf)
    out["confirm"] = {
        "confirmed": {"n": int(cd["conf"].sum()), **desc(cd[cd["conf"]]["f20"], "f20"), **desc(cd[cd["conf"]]["f60"], "f60")},
        "failed": {"n": int((~cd["conf"]).sum()), **desc(cd[~cd["conf"]]["f20"], "f20"), **desc(cd[~cd["conf"]]["f60"], "f60")},
        "p_f20": perm_p(cd[cd["conf"]]["f20"].values, cd[~cd["conf"]]["f20"].values),
        "p_f60": perm_p(cd[cd["conf"]]["f60"].values, cd[~cd["conf"]]["f60"].values),
    }

    # 20 日结构确认
    s20 = []
    for i in keep:
        j = i + 20
        if j + 60 >= n:
            continue
        r, a = p.iloc[i], p.iloc[j]
        ok = (a["above20"] >= 0.55) and (a["ew_index"] > r["ew_index"]) and (
            a["ew_index"] / p.iloc[i + 1:j + 1]["ew_index"].min() > 0.98
        )
        s20.append({"conf": ok,
                    "g60": (p.iloc[j + 60]["ew_index"] / a["ew_index"] - 1),
                    "g100": (p.iloc[j + 100]["ew_index"] / a["ew_index"] - 1) if j + 100 < n else np.nan})
    s20d = pd.DataFrame(s20)
    out["structural20"] = {
        "confirmed": {"n": int(s20d["conf"].sum()), **desc(s20d[s20d["conf"]]["g60"], "g60")},
        "failed": {"n": int((~s20d["conf"]).sum()), **desc(s20d[~s20d["conf"]]["g60"], "g60")},
        "p_g60": perm_p(s20d[s20d["conf"]]["g60"].values, s20d[~s20d["conf"]]["g60"].values),
    }

    # 2024 / 2026 个案
    def case(d: str) -> dict:
        t = pd.Timestamp(d)
        q, ix = p.loc[t], idx.loc[t]
        return {
            "date": d, "hs300_close": round(float(ix["close"]), 2),
            "hs300_low": round(float(ix["low"]), 2),
            "above20_pct": round(float(q["above20"]) * 100, 1),
            "above20_prev_pct": round(float(q["above20_prev"]) * 100, 1),
            "d_above_pp": round(float(q["d_above"]) * 100, 1),
            "med_ret_pct": round(float(q["med_ret"]) * 100, 2),
            "limit_up": int(q["limit_up"]),
            "amt_ratio": round(float(q["amt_ratio2"]), 2),
            "limit_up_300": bool(q["limit_up"] >= 300),
        }

    out["cases"] = {"2024_09_19": case("2024-09-19"), "2024_09_24": case("2024-09-24"),
                    "2026_11_27": case("2026-11-27")}

    # 策略与对照
    eq, pos, events = ev.run(p, idx, prm)
    out["strategy"] = {**ev.stats(eq), "avg_pos_pct": round(float(pos.mean()) * 100, 1)}
    common = eq.index
    bh = idx.loc[common, "close"] / idx.loc[common, "close"].iloc[0]
    out["buy_hold"] = ev.stats(bh)
    r = bh.pct_change().fillna(0)
    out["always_60"] = ev.stats((1 + 0.6 * r).cumprod())
    overlay = 0.6 + 0.4 * (pos / prm.w_confirmed).clip(0, 1)
    out["overlay_60_40"] = ev.stats((1 + overlay * r).cumprod())
    out["events_n"] = len(events)
    pnl = [x.get("pnl_pct") for x in events if x.get("pnl_pct") is not None]
    out["event_pnl"] = {
        "n": len(pnl), "win_pct": round(float(np.mean(np.array(pnl) > 0)) * 100, 1),
        "mean_pct": round(float(np.mean(pnl)), 2), "median_pct": round(float(np.median(pnl)), 2),
        "min_pct": round(float(np.min(pnl)), 2), "max_pct": round(float(np.max(pnl)), 2),
    }

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
