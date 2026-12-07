"""三种用法对比：JB0 六格策略 vs 行业 ETF 等权 vs 宽基 ETF 等权（同样 60 万）。

问题（2026-12-07）：60 万，① 交给 /etf-intraday 的 JB0；② 平均买入每个行业 ETF；
③ 平均买入每个宽基 ETF —— 三者差多少。

## 口径（先写死，再跑）

- 窗口：2019-12-02（JB0 实施段起点）→ ETF 日线末日。
- 篮子：**等权、买入后不调仓**。每个标的是一个「槽位」，权重 = 1/槽位数。
  槽位对应的 ETF **上市那天起才买**（买不到的钱按 511010 国债 ETF 计息）——
  这与 JB0「剩余资金买国债」是同一个现金口径，避免「2019 年就买到 2021 年才成立的
  电新 ETF」这种不可能事件。另给「只用起点已上市产品」和「年度再平衡」做敏感性。
- 行业槽位：`etf_watch` 的 20 个行业分类（`_diag_industry_etf_asym.classify`，唯一产地），
  每行业取该日 20 日均成交额最大的一只。
- 宽基槽位：按指数关键字分组（上证50 / 沪深300 / 中证500 / 中证1000 / 创业板 / 深证100 /
  科创50 / 中证A500 / 中证2000 / 北证50），每组取该日 20 日均额最大的一只 ——
  不按「份额」等权，否则同一个沪深300 的 20 只份额会把权重偷给同一个指数。
- 收益：`close_adj`（含分红与份额折算，`core._dejump` 摊平折算），不是原始市价。
- 成本：0.5bp/边（真实佣金口径，account-runbook §0）；JB0 的回测口径是 6bp/边。
- JB0：读 `_diag_etf_rerun_variants_result.json` 的 V0 行，不在这里重算（第二个产地）。

    backend/.venv/Scripts/python.exe analysis/_diag_bh_vs_jb0.py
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
import etf_watch  # noqa: E402
import etf_watch_leg2_bond as LB  # noqa: E402

OUT = Path(__file__).resolve().parent / "_diag_bh_vs_jb0_result.json"
JB0_SRC = Path(__file__).resolve().parent / "_diag_etf_rerun_variants_result.json"

START = pd.Timestamp("2019-12-02")
COST = 0.00005          # 0.5bp/边
MIN_AMT = 5e6           # 槽位可买门槛：20 日均额 ≥500 万（3 万一笔占 ADV 0.6%）
INIT = 600_000.0
BOND = "511010.SH"

# 顺序敏感：先具体后宽泛（中证1000 必须在 中证100 之前；创业板 会匹配 创业板50）
BROAD = [
    ("上证50", ["上证50"]),
    ("沪深300", ["沪深300"]),
    ("中证500", ["中证500"]),
    ("中证1000", ["中证1000"]),
    ("创业板", ["创业板"]),
    ("深证100", ["深证100"]),
    ("科创50", ["科创50"]),
    ("中证A500", ["中证A500", "A500"]),
    ("中证2000", ["中证2000"]),
    ("北证50", ["北证50"]),
]


def raw_panel() -> pd.DataFrame:
    """全量 ETF 日线（含宽基），复权与 `core.load` 同一套函数。"""
    etf, meta = etf_watch.fresh_etf()
    inst = pd.read_parquet(core.INST_FILE)[["symbol", "name"]]
    d = etf.merge(inst, on="symbol", how="left")
    d["date"] = pd.to_datetime(d["date"])
    d["industry"] = [core.classify(str(n), str(s)) for n, s in zip(d["name"], d["symbol"])]
    d = d.sort_values(["symbol", "date"])
    g = d.groupby("symbol", sort=False)
    d["px"] = g["close"].transform(core._dejump)
    g = d.groupby("symbol", sort=False)
    d["close_adj"] = g["px"].transform(lambda s: (1 + s.ffill().pct_change().fillna(0)).cumprod())
    d["amt20"] = g["amount"].transform(lambda s: s.rolling(20, min_periods=10).mean())
    return d, meta


def _pick(g: pd.DataFrame) -> dict | None:
    g = g[g["amt20"].notna() & (g["amt20"] > 0)]
    if g.empty:
        return None
    r = g.sort_values("amt20", ascending=False).iloc[0]
    return dict(symbol=str(r["symbol"]), name=str(r["name"]),
                amt20_yi=round(float(r["amt20"]) / 1e8, 2))


def slots(d: pd.DataFrame, kind: str, start: pd.Timestamp) -> dict:
    """每个槽位 = (首个可买日, 代表标的)。kind ∈ {industry, broad}。

    `start` 之前已上市的，代表标的在 **窗口起点** 按当日 20 日均额选 —— 若在「全历史第一天」
    选，会选中 2014 年那批小产品（券商→512070 证券保险 0.62 亿，而起点当天 512880 有 4.7 亿）。
    """
    out = {}
    if kind == "industry":
        universe = {str(k): ("industry", str(k)) for k in d["industry"].dropna().unique()}
    else:
        names = d[["symbol", "name"]].drop_duplicates("symbol")
        universe = {}
        for label, kws in BROAD:
            sym = set(names[names["name"].str.contains("|".join(kws), regex=True, na=False)]["symbol"])
            universe[label] = ("symbols", sym)
    for label, (mode, key) in universe.items():
        g = d[d["industry"] == key] if mode == "industry" else d[d["symbol"].isin(key)]
        ok = g[g["amt20"].notna() & (g["amt20"] >= MIN_AMT) & (g["date"] >= start)]
        if ok.empty:
            out[label] = None
            continue
        first = pd.Timestamp(ok["date"].min())
        pick = _pick(g[g["date"] == first])
        out[label] = None if pick is None else dict(first=str(first.date()), **pick)
    return out


def nav(specs: dict, d: pd.DataFrame, sessions: list[pd.Timestamp],
        bond: pd.Series, rebalance: bool = False) -> tuple[pd.Series, list]:
    """槽位等权；标的未上市前该槽位按国债计息。"""
    live = {k: v for k, v in specs.items() if v is not None}
    n = len(live)
    px = d[d["symbol"].isin({v["symbol"] for v in live.values()})]
    p = px.pivot(index="date", columns="symbol", values="close_adj").reindex(sessions)
    b = bond.reindex(sessions).ffill().pct_change().fillna(0.0)
    vals = {k: INIT / n for k in live}
    w = {k: 1.0 / n for k in live}          # 目标权重（按当前总值的比例）
    total = INIT
    out, prev = [], {}
    for t in sessions:
        for k, v in live.items():
            s = v["symbol"]
            cur = p.at[t, s] if s in p.columns else np.nan
            if pd.isna(cur):
                vals[k] *= 1 + float(b.get(t, 0.0))     # 未上市/停牌：按国债
            elif k not in prev or pd.isna(prev.get(k, np.nan)):
                vals[k] *= 1 + float(b.get(t, 0.0))     # 上市首日：当日仍按国债，次日起跟涨跌
            else:
                vals[k] *= float(cur / prev[k])
            prev[k] = cur
        total = float(sum(vals.values()))
        out.append(total)
        if rebalance and t.month == 12 and t.day >= 25:
            for k in vals:
                vals[k] = total / n
    s = pd.Series(out, index=pd.DatetimeIndex(sessions))
    return s / s.iloc[0] * INIT * (1 - COST), [f"{k}←{v['first']}:{v['symbol']}{v['name']}"
                                             for k, v in live.items()]


def metrics(s: pd.Series, label: str) -> dict:
    s = s.dropna()
    yrs = (s.index[-1] - s.index[0]).days / 365.25
    total = float(s.iloc[-1] / s.iloc[0] - 1)
    cagr = float((s.iloc[-1] / s.iloc[0]) ** (1 / yrs) - 1)
    ddser = s / s.cummax() - 1
    dd = float(ddser.min())
    r20 = s.pct_change(20)
    yearly = {}
    for y, g in s.groupby(s.index.year):
        if len(g) > 1:
            yearly[str(y)] = round(float(g.iloc[-1] / g.iloc[0] - 1), 4)
    return dict(label=label, years=round(yrs, 2), total=round(total, 4),
                cagr=round(cagr, 4), mdd=round(dd, 4),
                mdd_date=str(ddser.idxmin().date()),
                worst20=round(float(r20.min()), 4),
                ratio=round(cagr / abs(dd), 3) if dd < 0 else None,
                end_value=round(INIT * (1 + total), 0), yearly=yearly)


def main() -> None:
    d_raw, meta = raw_panel()
    # 交易日历取 ETF 日线自己的日期（backfill 止 11-17，日分区到 12-04），
    # 与 JB0 回测的 12-04 末日对齐；不再用指数日历截断以免窗口差 11 个交易日。
    cal = sorted(pd.DatetimeIndex(d_raw["date"].unique()))
    sessions = [t for t in cal if START <= t <= pd.Timestamp(d_raw["date"].max())]

    # 现金腿口径：511010 的总收益必须用「净值 + 逐笔分红还原」（唯一产地 leg2_bond）。
    # 用 ETF 市价 pct_change 会漏掉 7 次现金分红，把 2.93%/年 算成 2.52%/年（已踩）。
    bond = LB.bond_total_return()[0]
    bond = bond.reindex(sorted(set(bond.index) | set(sessions))).ffill().reindex(sessions).ffill()

    ind_all = slots(d_raw, "industry", sessions[0])
    broad_all = slots(d_raw, "broad", sessions[0])
    # 起点已上市子集（敏感性）：只保留首个可买日 ≤ 起点
    ind_now = {k: (v if v and pd.Timestamp(v["first"]) <= sessions[0] else None) for k, v in ind_all.items()}
    broad_now = {k: (v if v and pd.Timestamp(v["first"]) <= sessions[0] else None) for k, v in broad_all.items()}

    rows, notes = [], {}
    for tag, specs, reb in (
        ("行业等权·20 槽位（上市即买，未上市现金买国债）", ind_all, False),
        ("行业等权·20 槽位·年度再平衡", ind_all, True),
        ("行业等权·只用起点已上市 14 个行业", ind_now, False),
        ("宽基等权·10 槽位（上市即买，未上市现金买国债）", broad_all, False),
        ("宽基等权·只用起点已上市 6 个指数", broad_now, False),
    ):
        s, detail = nav(specs, d_raw, sessions, bond, rebalance=reb)
        rows.append(metrics(s, tag))
        notes[tag] = detail

    jb0 = None
    if JB0_SRC.exists():
        v = json.loads(JB0_SRC.read_text(encoding="utf-8"))
        for r in v.get("rows", []):
            if str(r.get("tag", "")).startswith("V0 "):
                jb0 = dict(label="JB0 六格策略（V0 回测，6bp/边）", years=7.01,
                           total=r["total"], cagr=r["ann"], mdd=r["mdd"],
                           worst20=r["worst20"], ratio=r["ratio"],
                           end_value=round(INIT * (1 + r["total"]), 0),
                           trades=r.get("trades"), leg1_expo=r.get("leg1_expo"),
                           yearly=r.get("yearly"))

    # 风险对齐：把每个篮子按 w 配国债，使 MDD 落到 JB0 的 −18.05%，再看年化还剩多少。
    NAVS = {}
    for tag, specs in (("IND", ind_all), ("BRD", broad_all)):
        s, _ = nav(specs, d_raw, sessions, bond)
        NAVS[tag] = s / s.iloc[0]
    b = bond.reindex(sessions).ffill()
    b = (b / b.iloc[0]).reindex(NAVS["IND"].index).ffill()
    matched = {}
    target = abs(jb0["mdd"]) if jb0 else 0.1805
    for tag in NAVS:
        best = None
        for w in np.arange(0.05, 0.95, 0.01):
            m = (NAVS[tag] * w + b * (1 - w)).pct_change().fillna(0).add(1).cumprod()
            dd = float((m / m.cummax() - 1).min())
            if abs(dd) <= target and (best is None or w > best[0]):
                best = (float(w), dd)
        if best:
            w, dd = best
            m = (NAVS[tag] * w + b * (1 - w))
            yrs = (m.index[-1] - m.index[0]).days / 365.25
            matched[tag] = dict(equity_weight=round(w, 2), mdd=round(dd, 4),
                                cagr=round(float((m.iloc[-1] / m.iloc[0]) ** (1 / yrs) - 1), 4),
                                end_value=round(INIT * float(m.iloc[-1] / m.iloc[0]), 0))
    bond_s = b
    bond_cagr = float((bond_s.iloc[-1] / bond_s.iloc[0]) ** (1 / ((bond_s.index[-1] - bond_s.index[0]).days / 365.25)) - 1)

    # 月度净值（画图用）
    charts = {tag: [[str(t.date()), round(float(v), 4)]
                    for t, v in (s / s.iloc[0]).resample("ME").last().dropna().items()]
              for tag, s in NAVS.items()}

    out = dict(built_at=pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
               window=[str(sessions[0].date()), str(sessions[-1].date())],
               cost_per_edge_bp=0.5, init=INIT, data_meta=meta,
               bond_511010_cagr=round(bond_cagr, 4),
               industry_slots=ind_all, broad_slots=broad_all,
               rows=rows, jb0=jb0, notes=notes,
               risk_matched=matched, charts=charts)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(dict(window=out["window"], rows=rows, jb0=jb0), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
