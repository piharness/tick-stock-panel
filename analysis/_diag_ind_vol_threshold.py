"""行业 ETF 波动分位 → 前瞻风险：化工 vs 有色。

回答的问题（不是套利，是额外信息）：
- 化工 / 有色 ETF 在「日内 / 3-5 天」波动达到多大时，未来 5/20 日回撤（左尾）明显加深、需要规避？
- 同一个「绝对波动」数值，对化工和对有色是不是同一档风险？（答案是：不是，要看分位）

口径：
- 波动用「相对该行业自身历史的分位」，不用绝对百分比 —— 因为有色/化工的 baseline vol 天然不同。
- vol5 = 5 日已实现波动（日收益 std）；irange5 = 5 日平均日内振幅（(high-low)/prev_close）。
- 分位 = 每行业 rolling(500, min_periods=200).rank(pct=True)，只用历史数据、无前视。
- 前瞻风险：从 t 收盘持有，未来 5/20 日的最大回撤 MDD 与收益，含左尾 p10。
- 复用 _diag_industry_etf_asym 的 load/aggregate/classify（分类唯一实现点），不动生产代码。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from _diag_industry_etf_asym import load, industry_nav, ROOT

OUT = ROOT / "analysis/_diag_ind_vol_threshold_result.json"
FOCUS = ["化工", "有色"]
PCT_BINS = [(0.0, 0.30, "低波 <30"), (0.30, 0.50, "中低 30-50"),
            (0.50, 0.70, "中 50-70"), (0.70, 0.90, "高波 70-90"),
            (0.90, 1.01, "极高 >90")]


def add_features(d: pd.DataFrame) -> pd.DataFrame:
    """在 ETF 层补 5 日波动、日内振幅，再按成交额聚合成行业-日面板。"""
    d = d.sort_values(["symbol", "date"])
    g = d.groupby("symbol", sort=False)
    d["vol5"] = g["ret"].transform(lambda s: s.rolling(5, min_periods=3).std())
    prev = g["close_adj"].shift(1)
    d["irange"] = (d["hi_adj"] - d["lo_adj"]) / prev.where(prev > 0)
    d["irange5"] = g["irange"].transform(lambda s: s.rolling(5, min_periods=3).mean())

    x = d[d["liquid"] & d["dd52"].notna()].copy()
    x["w"] = x["amount"]
    rows = []
    for (ind, dt), grp in x.groupby(["industry", "date"], sort=True):
        w = grp["w"].to_numpy(float)
        w = w / w.sum()
        r = {"industry": ind, "date": dt, "n_etf": len(grp), "amt": float(grp["amount"].sum())}
        for c in ("ret", "vol5", "vol20", "irange5"):
            key = "ind_ret" if c == "ret" else c
            v = grp[c].to_numpy(float)
            m = ~np.isnan(v)
            r[key] = float(np.sum(v[m] * w[m]) / w[m].sum()) if m.any() else np.nan
        rows.append(r)
    return pd.DataFrame(rows)


def forward_mdd(nav: pd.DataFrame, h: int) -> pd.DataFrame:
    """每个行业每天：未来 h 日的最大回撤（<=0，从 t 收盘起算）。"""
    fwd_min = nav.iloc[::-1].rolling(h + 1, min_periods=2).min().iloc[::-1]
    return fwd_min / nav - 1.0


def main() -> None:
    d, inst = load()
    panel = add_features(d)

    # 每行业波动分位（历史滚动，无前视）
    panel = panel.sort_values(["industry", "date"])
    for c in ("vol5", "vol20", "irange5"):
        panel[f"{c}_pct"] = panel.groupby("industry")[c].transform(
            lambda s: s.rolling(500, min_periods=200).rank(pct=True)
        )

    # 行业 NAV + 前瞻 MDD
    nav = industry_nav(panel)
    mdd5 = forward_mdd(nav, 5)
    mdd20 = forward_mdd(nav, 20)
    # 前瞻收益（t+1 收盘进场，持有 h 日）
    fwd = {}
    for h in (5, 20):
        fwd[h] = (nav.shift(-(h + 1)) / nav.shift(-1) - 1.0)

    # 长格式合并
    panel = panel.merge(mdd5.stack().rename("mdd5"), on=["date", "industry"], how="left")
    panel = panel.merge(mdd20.stack().rename("mdd20"), on=["date", "industry"], how="left")
    for h in (5, 20):
        panel = panel.merge(fwd[h].stack().rename(f"fwd{h}"), on=["date", "industry"], how="left")

    panel["pool"] = "全行业"

    res: dict = {"meta": {
        "rows": int(len(panel)),
        "industries": int(panel.industry.nunique()),
        "start": str(panel.date.min().date()), "end": str(panel.date.max().date()),
        "pct_window": "rolling(500, min_periods=200)",
    }}

    # 1) baseline 波动（中位）—— 化工 vs 有色 vs 全行业
    res["baseline_vol"] = {}
    for scope in FOCUS + ["全行业"]:
        sub = panel if scope == "全行业" else panel[panel.industry == scope]
        res["baseline_vol"][scope] = {
            "vol5_med": round(float(sub["vol5"].median()) * 100, 2),
            "vol20_med": round(float(sub["vol20"].median()) * 100, 2),
            "irange5_med": round(float(sub["irange5"].median()) * 100, 2),
            "n": int(len(sub)),
        }

    # 2) 波动分位 → 前瞻风险（MDD5/20, fwd5/20, p10）
    def bucket_report(scope: str, col: str):
        sub = panel if scope == "全行业" else panel[panel.industry == scope]
        out = []
        for lo, hi, lab in PCT_BINS:
            m = (sub[f"{col}_pct"] >= lo) & (sub[f"{col}_pct"] < hi)
            seg = sub[m]
            if len(seg) < 30:
                continue
            row = {"bin": lab, "n": int(len(seg))}
            for h in (5, 20):
                md = seg[f"mdd{h}"].dropna()
                fd = seg[f"fwd{h}"].dropna()
                row[f"mdd{h}_med"] = round(float(md.median()) * 100, 2)
                row[f"mdd{h}_p10"] = round(float(np.percentile(md, 10)) * 100, 2)
                row[f"fwd{h}_ev"] = round(float(fd.mean()) * 1e4, 1)
                row[f"fwd{h}_p10"] = round(float(np.percentile(fd, 10)) * 1e4, 1)
            out.append(row)
        return out

    res["vol5_pct_risk"] = {s: bucket_report(s, "vol5") for s in FOCUS + ["全行业"]}
    res["irange5_pct_risk"] = {s: bucket_report(s, "irange5") for s in FOCUS + ["全行业"]}

    # 3) 绝对波动阈值：各分位下 vol5 / irange5 的绝对水平（化工 vs 有色）
    res["abs_threshold"] = {}
    for col, unit in (("vol5", "%/日"), ("irange5", "%/日")):
        res["abs_threshold"][col] = {}
        for scope in FOCUS:
            sub = panel[panel.industry == scope][col].dropna()
            res["abs_threshold"][col][scope] = {
                f"p{int(p*100)}": round(float(sub.quantile(p)) * 100, 2)
                for p in (0.30, 0.50, 0.70, 0.90, 0.95)
            }

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"写入 {OUT}\n")

    # ---- 可读输出 ----
    print("=== baseline 波动（中位） ===")
    print(pd.DataFrame(res["baseline_vol"]).T.to_string())
    for scope in FOCUS + ["全行业"]:
        print(f"\n=== {scope} | vol5 分位 → 前瞻风险 ===")
        print(pd.DataFrame(res["vol5_pct_risk"][scope]).to_string(index=False))
    for scope in FOCUS:
        print(f"\n=== {scope} | 日内振幅 irange5 分位 → 前瞻风险 ===")
        print(pd.DataFrame(res["irange5_pct_risk"][scope]).to_string(index=False))
    print("\n=== 绝对波动阈值（vol5, %/日） ===")
    print(pd.DataFrame(res["abs_threshold"]["vol5"]).T.to_string())
    print("\n=== 绝对日内振幅阈值（irange5, %/日） ===")
    print(pd.DataFrame(res["abs_threshold"]["irange5"]).T.to_string())


if __name__ == "__main__":
    main()
