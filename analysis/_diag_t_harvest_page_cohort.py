"""底仓 T × /etf-intraday 状态标签：matched cohort 诊断与前向登记准备。

## 研究问题

在“已经通过底仓 T 四条筛选”的行业代表 ETF 中，再加上 `/etf-intraday` 的
CANDIDATE 状态标签，是否提高 T 的短窗出清概率、降低尾部、提高每档日收益？
这不是“谁的历史净收益高”的排名：整窗净收益混入了底仓 β、暴露时长和期末库存。

## 设计（历史诊断，不是确认性结论）

- 宇宙：`_scan_matrix.parquet` 每行业每日的最优 ETF（页面实际载体），
  不把同行业多份额当日重复计数。
- 处理组：页面 `status == CANDIDATE`（R1 位置 + R2 波动形态 + R3 环境 + F6 容量）。
- 对照组：同一天通过底仓 T 四条筛选，但不是 CANDIDATE。
- 匹配：同一交易日精确匹配，按 `amp20 / dd250 / log(amt20)` 标准化欧氏距离 1:2
  最近邻，caliper=0.75；有放回。控制变量是载体自身特征，不用页面标签。
- 结果：20 个交易日完整观察，不完整者不进历史队列，避免右截尾。
- 出清：次日起日线 high 触及 `ceil(entry×1.015)`；MAE 用日终 close。
- `q90`：Kaplan-Meier；若 20 日生存率仍 >10%，记为 `>20`，不假装估出。
- `每档日收益`：单档 25% 资金。出清按目标价、扣双边万 1，除以占用天数；
  未出清按第 20 日收盘盯市、不扣卖出费，除以 20。不是账户净值收益。
- 区间：自然月簇 bootstrap（有放回抽月份），不是按行业-日行数。
- 历史诊断只用于设计；确认必须靠 `etf_t_page_increment_prereg.json` 的前向队列。

用法：backend/.venv/Scripts/python.exe analysis/_diag_t_harvest_page_cohort.py
"""

from __future__ import annotations

import importlib.util
import json
import math
import statistics
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
BACKFILL = DATA / "backfill_20261117" / "etf_daily_full.parquet"
INCREMENT = DATA / "kline_etf_daily" / "date=*" / "part.parquet"
SCAN = DATA / "etf_watch" / "_scan_matrix.parquet"
OUT = DATA / "_diag_t_harvest_page_cohort.json"

EVENT_START = "2018-06-25"
EVENT_END = "2026-12-10"
HOLD = 20
TARGET = 0.015
COST = 0.0001
MATCH_K = 2
CALIPER = 0.75
FEATURES = ("amp20", "dd250", "log_amt20")
PRIMARY = "c5"
BOOT_N = 4000
SEED = 20261210

_SPEC = importlib.util.spec_from_file_location(
    "t_harvest_sweep", ROOT / "analysis/_diag_t_harvest_sweep.py"
)
assert _SPEC and _SPEC.loader
harvest = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(harvest)


def load_bars(symbols: list[str]) -> dict[str, list[dict]]:
    """全量历史 + 增量，按符号-日期去重后计算 T 四筛与前视安全特征。"""
    cols = ["symbol", "date", "open", "high", "low", "close", "volume", "amount"]
    full = harvest.pl.scan_parquet(str(BACKFILL)).filter(
        harvest.pl.col("symbol").is_in(symbols)
    ).select(cols).collect().with_columns(harvest.pl.col("volume").cast(harvest.pl.Float64))
    inc = harvest.pl.scan_parquet(INCREMENT, hive_partitioning=True).filter(
        harvest.pl.col("symbol").is_in(symbols)
    ).select(cols).collect().with_columns(harvest.pl.col("volume").cast(harvest.pl.Float64))
    df = harvest.pl.concat([full, inc]).unique(
        subset=["symbol", "date"], keep="last"
    ).sort(["symbol", "date"])
    out: dict[str, list[dict]] = {s: [] for s in symbols}
    for row in df.to_dicts():
        row["date"] = str(row["date"])
        out[row["symbol"]].append(row)
    for bars in out.values():
        harvest.add_screen(bars)
        for i, b in enumerate(bars):
            amp = [x["amp"] for x in bars[max(0, i - 19):i + 1]]
            amt = [x["amount"] for x in bars[max(0, i - 19):i + 1]]
            b["amp20"] = statistics.median(amp)
            b["amt20"] = statistics.mean(amt)
            b["dd250"] = b["close"] / max(
                x["close"] for x in bars[max(0, i - 249):i + 1]
            ) - 1
            b["log_amt20"] = math.log1p(max(b["amt20"], 0.0))
    return out


def outcome(bars: list[dict], i: int) -> dict:
    """T 单笔结果；调用方保证 i+20 存在。"""
    b = bars[i]
    future = bars[i + 1:i + 1 + HOLD]
    target = harvest.ceil_tick(b["close"] * (1 + TARGET))
    clear = next((h for h, x in enumerate(future, 1) if x["high"] >= target), None)
    holds = list(range(1, HOLD + 1))
    mae = min(x["close"] / b["close"] - 1 for x in future)
    if clear:
        slot_ret = target / b["close"] - 1 - COST
        slot_days = clear
    else:
        slot_ret = future[-1]["close"] / b["close"] - 1
        slot_days = HOLD
    return {
        "clear_day": clear,
        "c5": int(clear is not None and clear <= 5),
        "c10": int(clear is not None and clear <= 10),
        "c20": int(clear is not None),
        "mae": mae,
        "slot_ret": slot_ret,
        "slot_days": slot_days,
        "slot_per_day": slot_ret / slot_days,
        "target": target,
        "holds": holds,
    }


def km_quantile(rows: list[dict], q: float) -> int | None:
    """Kaplan-Meier 分位；20 日后仍 > 目标未出清比例时返回 None（记作 >20）。"""
    if not rows:
        return None
    events = [r["clear_day"] for r in rows]
    survival = 1.0
    for h in range(1, HOLD + 1):
        at_risk = sum(1 for c in events if c is None or c >= h)
        died = sum(1 for c in events if c == h)
        if at_risk:
            survival *= 1 - died / at_risk
        if survival <= 1 - q:
            return h
    return None


def metrics(rows: list[dict]) -> dict:
    if not rows:
        return {"n": 0}
    clear = [r["clear_day"] for r in rows if r["clear_day"] is not None]
    return {
        "n": len(rows),
        "c5": round(float(np.mean([r["c5"] for r in rows])), 4),
        "c10": round(float(np.mean([r["c10"] for r in rows])), 4),
        "c20": round(float(np.mean([r["c20"] for r in rows])), 4),
        "not_clear20": round(float(np.mean([not r["c20"] for r in rows])), 4),
        "median_clear": km_quantile(rows, 0.5),
        "q90_clear": km_quantile(rows, 0.9),
        "q90_censored": km_quantile(rows, 0.9) is None,
        "mae_mean": round(float(np.mean([r["mae"] for r in rows])), 4),
        "mae_median": round(float(np.median([r["mae"] for r in rows])), 4),
        "mae_p10": round(float(np.percentile([r["mae"] for r in rows], 10)), 4),
        "slot_per_day_mean": round(float(np.mean([r["slot_per_day"] for r in rows])), 6),
        "slot_per_day_median": round(float(np.median([r["slot_per_day"] for r in rows])), 6),
        "median_hold_cleared": statistics.median(clear) if clear else None,
    }


def build_cohort(bars: dict[str, list[dict]]) -> pd.DataFrame:
    scan = pd.read_parquet(SCAN)
    scan["date"] = scan["date"].astype(str)
    scan = scan[(scan["date"] >= EVENT_START) & (scan["date"] <= EVENT_END)]
    pos = {s: {b["date"]: i for i, b in enumerate(rows)} for s, rows in bars.items()}
    out = []
    for r in scan.itertuples():
        i = pos.get(r.best_symbol, {}).get(r.date)
        if i is None or i + HOLD >= len(bars[r.best_symbol]):
            continue
        b = bars[r.best_symbol][i]
        if not b.get("ok"):
            continue
        o = outcome(bars[r.best_symbol], i)
        out.append({
            "date": r.date, "industry": r.industry, "symbol": r.best_symbol,
            "page_state": r.state, "page_status": r.status,
            "treat": r.status == "CANDIDATE",
            "amp20": b["amp20"], "dd250": b["dd250"], "amt20": b["amt20"],
            "log_amt20": b["log_amt20"],
            **o,
        })
    return pd.DataFrame(out)


def nearest_match(df: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """同日 1:2 最近邻；返回处理行+匹配控制索引，及样本审计。"""
    scale = df[list(FEATURES)].std(ddof=0).replace(0, 1.0)
    z = (df[list(FEATURES)] / scale).to_numpy(float)
    pairs: list[tuple[int, list[int], float]] = []
    unmatched = 0
    no_date_control = 0
    for date, day in df.groupby("date", sort=False):
        ti = list(day.index[day["treat"]])
        ci = list(day.index[~day["treat"]])
        if not ti:
            continue
        if not ci:
            no_date_control += len(ti)
            continue
        cz = z[[df.index.get_loc(x) for x in ci]]
        for idx in ti:
            row_pos = df.index.get_loc(idx)
            dist = np.sqrt(((cz - z[row_pos]) ** 2).mean(axis=1))
            order = np.argsort(dist)[:MATCH_K]
            picked = [ci[k] for k in order if dist[k] <= CALIPER]
            if not picked:
                unmatched += 1
                continue
            pairs.append((idx, picked, float(dist[order[0]])))
    matched_t = [df.loc[i] for i, _, _ in pairs]
    control_counts = {i: 0 for i in df.index}
    for _, picked, _ in pairs:
        for c in picked:
            control_counts[c] += 1
    audit = {
        "eligible_rows": len(df),
        "treated_before": int(df["treat"].sum()),
        "control_before": int((~df["treat"]).sum()),
        "treated_matched": len(pairs),
        "treated_without_same_date_control": no_date_control,
        "treated_outside_caliper": unmatched,
        "match_k": MATCH_K,
        "caliper": CALIPER,
        "match_rate": round(len(pairs) / max(1, int(df["treat"].sum())), 4),
        "control_reuse_max": max(control_counts.values()) if control_counts else 0,
        "months_treated_before": int(df.loc[df["treat"], "date"].str[:7].nunique()),
        "months_treated_matched": len({r["date"][:7] for r in matched_t}),
    }
    # 匹配平衡：用池化标准差，前后 SMD。
    balance = {}
    ct = df[~df["treat"]]
    matched_ctrl = pd.DataFrame([
        df.loc[c] for _, picked, _ in pairs for c in picked
    ])
    for f in FEATURES:
        sd = float(df[f].std(ddof=0)) or 1.0
        before = (float(df.loc[df["treat"], f].mean()) - float(ct[f].mean())) / sd
        after = (float(matched_t := np.mean([df.loc[i, f] for i, _, _ in pairs]))
                 - float(matched_ctrl[f].mean())) / sd if pairs else None
        balance[f] = {"smd_before": round(before, 3),
                      "smd_after": None if after is None else round(after, 3)}
    return pd.DataFrame(pairs, columns=["treated_idx", "control_idx", "distance"]), {
        "audit": audit, "balance": balance
    }


def bootstrap_diff(pairs: pd.DataFrame, df: pd.DataFrame) -> dict:
    """按自然月簇重采样处理组与同日匹配对照组，返回均值差 95% 区间。"""
    by_month: dict[str, list[tuple[dict, list[dict]]]] = {}
    for p in pairs.itertuples():
        t = df.loc[p.treated_idx].to_dict()
        c = [df.loc[i].to_dict() for i in p.control_idx]
        by_month.setdefault(t["date"][:7], []).append((t, c))
    months = sorted(by_month)
    rng = np.random.default_rng(SEED)
    out: dict[str, dict] = {}
    for key in ("c5", "c20", "mae", "slot_per_day"):
        point_t = [t[key] for m in months for t, _ in by_month[m]]
        point_c = [np.mean([x[key] for x in c]) for m in months for _, c in by_month[m]]
        point = float(np.mean(point_t) - np.mean(point_c))
        draws = []
        for _ in range(BOOT_N):
            picks = rng.choice(len(months), size=len(months), replace=True)
            ts = [t[key] for j in picks for t, _ in by_month[months[j]]]
            cs = [np.mean([x[key] for x in c])
                  for j in picks for _, c in by_month[months[j]]]
            draws.append(float(np.mean(ts) - np.mean(cs)))
        lo, hi = np.percentile(draws, [2.5, 97.5])
        out[key] = {
            "point": round(point, 6),
            "ci95": [round(float(lo), 6), round(float(hi), 6)],
            "months": len(months),
            "n_treated": len(point_t),
        }
    out["_meta"] = {"method": "natural-month cluster bootstrap",
                    "resamples": BOOT_N, "seed": SEED, "months": months}
    return out


def main() -> None:
    scan = pd.read_parquet(SCAN)
    scan["date"] = scan["date"].astype(str)
    scan = scan[(scan["date"] >= EVENT_START) & (scan["date"] <= EVENT_END)]
    symbols = sorted(scan["best_symbol"].dropna().astype(str).unique())
    bars = load_bars(symbols)
    df = build_cohort(bars)
    result: dict = {
        "meta": {
            "window": [EVENT_START, EVENT_END],
            "history_used_for_design": True,
            "forward_protocol": "analysis/etf_t_page_increment_prereg.json",
            "note": "历史诊断只用于设计，不是确认；确认必须走前向政策双账本",
            "universe": "每行业每日页面代表 ETF；同行业多份额不重复计数",
            "treatment": "页面 CANDIDATE（R1/R2/R3/F6）；不含60日段首冷却",
            "control": "同日通过 T 四条筛选但非 CANDIDATE",
            "execution_proxy": "信号日收盘入场；信号用当日完整OHLC ⇒ 日线代理偏乐观，非可实盘成交",
            "t_screen": "价格≥1；20日振幅中位≥2%；距250日高点≤−20%；20日均额≥1亿（上一张表同口径四条）",
            "matching": "同一交易日 + amp20/dd250/log_amt20 标准化欧氏 1:2 最近邻",
            "hold": HOLD, "target": TARGET, "cost": COST,
        },
        "sample": {
            "t_eligible_industry_days_full20": len(df),
            "treated_t_eligible_full20": int(df["treat"].sum()),
            "control_t_eligible_full20": int((~df["treat"]).sum()),
            "page_candidate_industry_days_all": int((scan["status"] == "CANDIDATE").sum()),
        },
    }
    if len(df) == 0:
        raise SystemExit("没有完整 20 日样本")
    pairs, match_audit = nearest_match(df)
    result["match"] = match_audit
    if pairs.empty:
        OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        print("无可用匹配；只写样本审计")
        return

    treated = [df.loc[i].to_dict() for i in pairs["treated_idx"]]
    controls = [df.loc[i].to_dict() for _, ps in pairs.iterrows() for i in ps["control_idx"]]
    result["metrics"] = {"treated": metrics(treated), "control": metrics(controls)}
    result["increment"] = bootstrap_diff(pairs, df)
    # 点估计按每个处理行的对照组均值再等权，避免热门控制被多次引用偷权重。
    result["metrics"]["control_per_treated_mean"] = {
        key: round(float(np.mean([
            np.mean([df.loc[i][key] for i in ps["control_idx"]])
            for _, ps in pairs.iterrows()
        ])), 6)
        for key in ("c5", "c10", "c20", "mae", "slot_per_day")
    }

    result["sample"].update({
        "matched_industries": sorted({r["industry"] for r in treated}),
        "matched_months": sorted({r["date"][:7] for r in treated}),
        "treated_symbols": sorted({r["symbol"] for r in treated}),
    })
    imbalanced = [
        f"{f}: |SMD|={abs(v['smd_after']):.2f}"
        for f, v in match_audit["balance"].items()
        if v["smd_after"] is not None and abs(v["smd_after"]) > 0.25
    ]
    reasons = []
    if match_audit["audit"]["months_treated_matched"] < 12:
        reasons.append(f"只有 {match_audit['audit']['months_treated_matched']} 个处理月簇，<12")
    if imbalanced:
        reasons.append("匹配后仍失衡：" + "；".join(imbalanced))
    if match_audit["audit"]["match_rate"] < 0.8:
        reasons.append(f"匹配率 {match_audit['audit']['match_rate']:.0%}，共同支撑不足")
    result["read"] = {
        "primary": PRIMARY,
        "status": "NOT_IDENTIFIABLE" if reasons else "EXPLORATORY_ONLY",
        "reasons": reasons,
        "note": "历史诊断样本相关且经历过设计迭代；不可作为规则。确认须走政策级前向双账本。",
    }
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({
        "sample": result["sample"], "match": result["match"],
        "treated": result["metrics"]["treated"],
        "control": result["metrics"]["control_per_treated_mean"],
        "increment": result["increment"],
    }, ensure_ascii=False, indent=1))
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
