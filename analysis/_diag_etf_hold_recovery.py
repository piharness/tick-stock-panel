"""「亏损补仓或硬抗等涨回来」能不能成立：行业 ETF 的回撤深度与恢复期实测。

上一份（`_diag_etf10_extremes.py`）证的是**幅度有底**：ETF 的 10 日跌幅分布比个股薄一个量级。
但「硬抗」赌的不是 10 日幅度，是**净值能回到前高**——这是两件不同的事：
幅度有底 ≠ 时间有底，更 ≠ 净值有底。

三个读数：
  A 恢复期：从 250 日高点回撤 -20/-30/-40% 后，回到前高要多少交易日；到样本末仍未恢复的比例。
  B 弹药：从高点每跌 10% 一档，历史上各档停留多久、最深到哪档、多少行业从未见过深档。
  C 永久性：行业净值当前距历史高点、历史最大回撤。

口径：20 个行业等权净值（`_diag_industry_etf_asym.industry_nav`，同行业多只 ETF 日收益等权），
2015-01 起。事件去重：同一行业恢复前不重复计事件。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _diag_industry_etf_asym as core  # noqa: E402
import etf_watch as ew  # noqa: E402

OUT = ROOT / "analysis/_diag_etf_hold_recovery_result.json"
LEVELS = [-0.20, -0.30, -0.40]
AMMO = [-0.10, -0.20, -0.30, -0.40, -0.50, -0.60]
WIN = 250


def build() -> pd.DataFrame:
    etf, meta = ew.fresh_etf()
    print(f"ETF 帧 {len(etf):,} 行，末日 {meta['last']}")
    d, _ = core.load(etf_raw=etf)
    panel = core.aggregate(d, require_fwd=False)
    nav = core.industry_nav(panel)
    nav = nav.loc[nav.index >= pd.Timestamp("2015-01-01")]
    print(f"行业净值 {nav.shape}，{nav.index.min().date()} ~ {nav.index.max().date()}")
    return nav


def recovery(nav: pd.DataFrame) -> pd.DataFrame:
    """每个行业、每个档位：首次跌破 → 回到事件日前高，需要多少交易日。

    同一档位内允许重复触发：恢复之后再次跌破才算新事件（`busy_until` 管这个），
    否则 20 个行业各只记一次，把 2018/2021/2024 三轮跌都压成一条。
    """
    rows = []
    for lv in LEVELS:
        for ind in nav.columns:
            s = nav[ind].dropna()
            hi = s.rolling(WIN, min_periods=200).max()
            dd = s / hi - 1.0
            busy_until = -1
            for pos in np.where((dd <= lv).to_numpy())[0]:
                if pos <= busy_until or pos < WIN:
                    continue
                target = float(hi.iloc[pos])
                after = s.iloc[pos + 1:]
                rec = after[after >= target]
                days = int(np.where(after.index == rec.index[0])[0][0] + 1) if len(rec) else None
                rows.append({
                    "ind": ind, "level": lv, "date": s.index[pos].date(),
                    "dd_at_event": round(float(dd.iloc[pos]) * 100, 1),
                    "days": days,
                    "recovered": days is not None,
                    "censored_days": int(len(after)) if days is None else None,
                })
                busy_until = pos + (days if days else len(after))
    return pd.DataFrame(rows)


def hold_after_dip(nav: pd.DataFrame) -> dict:
    """跌到某档位时买入，持有 1/2/3 年（250/500/750 交易日）的收益与胜率。

    这是「低吸 + 硬抗」最直接的期望读数：不看路径，只看到期是否赚钱。
    同一档位内按 250 日去重（同一段下跌只算一次），并给无条件买入的对照组 ——
    没有对照组，「跌深了买能赚」只是「A 股长期上涨」的同义反复。
    """
    def samples(dd: pd.Series, cond: pd.Series, gap: int = 250) -> list[int]:
        keep, last = [], -10 ** 9
        for p in np.where(cond.to_numpy())[0]:
            if p >= WIN and p - last >= gap:
                keep.append(int(p))
                last = int(p)
        return keep

    out = {}
    for lv in LEVELS:
        for h in (250, 500, 750):
            for tag, use_dd in (("dip", True), ("base", False)):
                vals = []
                for ind in nav.columns:
                    s = nav[ind].dropna()
                    dd = s / s.rolling(WIN, min_periods=200).max() - 1.0
                    cond = (dd <= lv) if use_dd else pd.Series(True, index=s.index)
                    for p in samples(dd, cond):
                        if p + h < len(s):
                            vals.append(float(s.iloc[p + h] / s.iloc[p] - 1.0))
                if not vals:
                    continue
                a = np.array(vals)
                out[f"{int(lv*100)}%_hold{h//250}y_{tag}"] = {
                    "n": int(len(a)),
                    "med_pct": round(float(np.median(a)) * 100, 1),
                    "mean_pct": round(float(a.mean()) * 100, 1),
                    "win_pct": round(float((a > 0).mean()) * 100, 1),
                    "p10_pct": round(float(np.percentile(a, 10)) * 100, 1),
                    "p90_pct": round(float(np.percentile(a, 90)) * 100, 1),
                }
    # 超额：低吸 − 同期无条件买入
    for lv in LEVELS:
        for h in (250, 500, 750):
            a, b = out.get(f"{int(lv*100)}%_hold{h//250}y_dip"), out.get(f"{int(lv*100)}%_hold{h//250}y_base")
            if a and b:
                a["excess_med_pp"] = round(a["med_pct"] - b["med_pct"], 1)
                a["excess_win_pp"] = round(a["win_pct"] - b["win_pct"], 1)
    return out


def main() -> None:
    nav = build()
    rec = recovery(nav)

    res = {
        "_meta": {
            "start": str(nav.index.min().date()), "end": str(nav.index.max().date()),
            "industries": int(nav.shape[1]), "n_days": int(len(nav)),
            "nav": "行业等权净值（同行业 ETF 日收益等权，未做分红复权）",
        },
        "recovery": {},
        "ammo": {},
        "per_industry": [],
    }

    print("\n=== A 恢复期（回到事件日前高所需交易日）===")
    for lv in LEVELS:
        g = rec[rec.level == lv]
        done = g[g.recovered].days
        cens = g[~g.recovered]
        res["recovery"][f"{int(lv*100)}%"] = {
            "n_events": int(len(g)),
            "n_recovered": int(len(done)),
            "pct_recovered": round(len(done) / len(g) * 100, 1) if len(g) else None,
            "days_p25": int(done.quantile(0.25)) if len(done) else None,
            "days_med": int(done.median()) if len(done) else None,
            "days_p75": int(done.quantile(0.75)) if len(done) else None,
            "days_max": int(done.max()) if len(done) else None,
            "censored_med": int(cens.censored_days.median()) if len(cens) else None,
            "censored_max": int(cens.censored_days.max()) if len(cens) else None,
        }
        r = res["recovery"][f"{int(lv*100)}%"]
        print(f"  {int(lv*100):>3}%: 事件 {r['n_events']:>3}  已恢复 {r['n_recovered']:>3}"
              f" ({r['pct_recovered']}%)  中位 {r['days_med']} 交易日"
              f"  p25/p75 {r['days_p25']}/{r['days_p75']}  最长 {r['days_max']}"
              + (f"  | 未恢复 {len(cens)} 个，已套 {r['censored_med']}~{r['censored_max']} 日"
                 if len(cens) else ""))

    # ---------- B 弹药：各档停留时间与触及频率
    print("\n=== B 弹药消耗（从 250 日高点的回撤档位）===")
    all_dd = []
    for ind in nav.columns:
        s = nav[ind].dropna()
        dd = (s / s.rolling(WIN, min_periods=200).max() - 1.0).dropna()
        all_dd.append(dd.rename(ind))
    DD = pd.concat(all_dd, axis=1)
    for lv in AMMO:
        hit = (DD <= lv)
        share = float(hit.to_numpy().mean()) * 100
        inds = int(hit.any().sum())
        res["ammo"][f"{int(lv*100)}%"] = {
            "day_share_pct": round(share, 2),
            "industries_ever": inds,
            "industries_total": int(DD.shape[1]),
        }
        print(f"  {int(lv*100):>3}%: 有 {share:>5.2f}% 的行业-日在此档以下，"
              f"{inds}/{DD.shape[1]} 个行业曾触及")

    # ---------- C 每个行业的永久性
    print("\n=== C 每个行业：历史最大回撤 / 当前距高点 ===")
    for ind in nav.columns:
        s = nav[ind].dropna()
        hi_all = s.cummax()
        dd = s / hi_all - 1.0
        mdd = float(dd.min())
        cur = float(dd.iloc[-1])
        peak = s.idxmax()
        back = bool(s.iloc[-1] >= s.max())
        res["per_industry"].append({
            "ind": ind, "mdd_pct": round(mdd * 100, 1),
            "now_dd_pct": round(cur * 100, 1),
            "peak_date": str(peak.date()), "at_high": back,
            "total_ret_pct": round(float(s.iloc[-1] / s.iloc[0] - 1) * 100, 1),
        })
    res["per_industry"].sort(key=lambda r: r["now_dd_pct"])
    for r in res["per_industry"]:
        print(f"  {r['ind']:<8} 最大回撤 {r['mdd_pct']:>7.1f}%  当前 {r['now_dd_pct']:>7.1f}%"
              f"  高点 {r['peak_date']}  累计 {r['total_ret_pct']:>8.1f}%")

    n_at_high = sum(1 for r in res["per_industry"] if r["at_high"])
    print(f"\n  样本末仍在历史高点的行业：{n_at_high}/{len(res['per_industry'])}")
    res["_meta"]["industries_at_high"] = n_at_high

    print("\n=== D 跌到档位就买、硬抗 1/2/3 年（dip vs 无条件买入 base）===")
    res["hold_after_dip"] = hold_after_dip(nav)
    for k, v in res["hold_after_dip"].items():
        if not k.endswith("_dip"):
            continue
        base = res["hold_after_dip"].get(k.replace("_dip", "_base"), {})
        print(f"  {k[:-4]:<12} n={v['n']:>4} 中位 {v['med_pct']:>6.1f}% 胜率 {v['win_pct']:>5.1f}%"
              f"   | base 中位 {base.get('med_pct', 0):>6.1f}% 胜率 {base.get('win_pct', 0):>5.1f}%"
              f"   | 超额 {v.get('excess_med_pp', 0):>6.1f}pp / {v.get('excess_win_pp', 0):>5.1f}pp")

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\n写出 {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
