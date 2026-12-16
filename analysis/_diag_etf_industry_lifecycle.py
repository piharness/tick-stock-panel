"""行业生命周期五态 × 行业 ETF 候选信号：分辨率与新鲜度研究。

产出：`analysis/_diag_etf_industry_lifecycle_result.json`（页面引用的研究快照）。

问题：`etf_intraday` 的候选来自「位置（dd 35–50%）× 高波（vol_pct>66%）× 市场门
× 容量」，没有行业自身的周期位置。把行业代表指数的因果五态（θ=25%）叠上去，
它到底增加信息，还是只是把同一批下跌换了个名字？

三个口径并排，避免拿一个口径的数字当另一个口径的证据：
  1. 生产候选口径：`data/etf_watch/_scan_matrix.parquet` 的 CANDIDATE 行 ×
     行业指数五态；收益 = 当时候选载体 `best_symbol` 的复权 close，信号日次日
     收盘进场，持有 5/20/60 个交易日，扣双边 6bp；
  2. 事件口径：生产候选的段首（同行业 60 交易日冷却），与实盘事件对齐；
  3. 指数口径：在行业指数自身算 dd/vol_pct 的同式信号（样本更大、但载体/位置
     定义与生产不同），用于检查方向是否同号。

研究结论（写进报告与页面）：
  - 五态的状态值本身不是买点；**状态年龄（进入该状态后的交易日数）**才是
    分辨率来源：候选落在「底部形成/下行 + 年龄≤30」时历史为正（方向性），年龄>30
    的底部形成转负。
  - 状态新鲜度是经验阈值：20/30/45/60 日敏感性同号，但独立月份/周期仍少，
    只能算「未被证伪」，页面必须显示每格样本量。

用法：
    backend/.venv/Scripts/python.exe analysis/_diag_etf_industry_lifecycle.py
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import industry_lifecycle as IL
from etf_intraday import REP_INDEX

OUT = Path(__file__).resolve().parent / "_diag_etf_industry_lifecycle_result.json"
SCAN = ROOT / "data" / "etf_watch" / "_scan_matrix.parquet"
ETF_ADJ = ROOT / "data" / "etf_lifecycle" / "daily_adj.parquet"
COST = 0.0006
FRESH = IL.FRESH_DAYS


def _cluster_stats(frame: pd.DataFrame, col: str, keys: list[str],
                   n_boot: int = 500) -> list[dict]:
    """按 keys 分组，报 n / 行业数 / 独立月数 / 均值 / 中位 / 胜率 / 月簇 bootstrap CI。"""
    out: list[dict] = []
    rng = np.random.default_rng(20261216)
    for key, g in frame.dropna(subset=[col]).groupby(keys):
        if not len(g):
            continue
        x = g[col]
        mo = g["date"].dt.to_period("M")
        uniq = mo.unique()
        groups = [x.values[np.where(mo.values == u)[0]] for u in uniq]
        means = np.empty(n_boot)
        for k in range(n_boot):
            pick = rng.integers(0, len(groups), size=len(groups))
            means[k] = np.concatenate([groups[i] for i in pick]).mean()
        lo, hi = np.percentile(means, [2.5, 97.5])
        kk = key if isinstance(key, tuple) else (key,)
        row = dict(zip(keys, kk))
        row.update(
            n=int(x.size), industries=int(g["industry"].nunique()), months=len(uniq),
            mean_bp=round(float(x.mean()) * 1e4, 1),
            med_bp=round(float(x.median()) * 1e4, 1),
            win_pct=round(float((x > 0).mean()) * 100, 1),
            ci_lo=round(float(lo) * 1e4, 1), ci_hi=round(float(hi) * 1e4, 1),
        )
        out.append(row)
    return out


def _add_forward(etf: pd.DataFrame, horizons=(5, 20, 60)) -> pd.DataFrame:
    etf = etf.assign(date=pd.to_datetime(etf["date"]))
    etf = etf.sort_values(["symbol", "date"]).drop_duplicates(["symbol", "date"], keep="last")
    g = etf.groupby("symbol", sort=False)
    for h in horizons:
        etf[f"fwd{h}"] = g["close"].shift(-(h + 1)) / g["close"].shift(-1) - 1 - COST
    return etf


def _state_panel() -> tuple[pd.DataFrame, dict]:
    frames = IL.load_index_frames(REP_INDEX)
    sp = IL.replay_states(REP_INDEX, frames=frames)
    sp = sp.rename(columns={"state": "istate", "age_days": "iage"})
    return sp, frames


def _production(panel: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    etf = _add_forward(pd.read_parquet(ETF_ADJ, columns=["symbol", "date", "close"]))
    fw = etf[["symbol", "date", "fwd5", "fwd20", "fwd60"]].rename(columns={"symbol": "best_symbol"})
    m = pd.read_parquet(SCAN)
    m["date"] = pd.to_datetime(m["date"])
    j = m.merge(panel, on=["date", "industry"], how="left").merge(
        fw, on=["best_symbol", "date"], how="left")
    cand = j[j["status"] == "CANDIDATE"].dropna(subset=["istate"]).copy()
    cand["fresh"] = cand["iage"] <= FRESH

    # 事件 = 候选段首 + 同行业 60 交易日冷却（与 etf_watch_experiments.build_events 同义）
    sessions = pd.DatetimeIndex(sorted(j["date"].unique()))
    sidx = {d: i for i, d in enumerate(sessions)}
    ev = []
    for _ind, g in cand.groupby("industry"):
        dates = set(g["date"])
        last = -10**9
        for _, r in g.sort_values("date").iterrows():
            i = sidx[r["date"]]
            prev_c = i > 0 and sessions[i - 1] in dates
            if not prev_c and i - last >= 60:
                last = i
                ev.append(r)
    events = pd.DataFrame(ev)
    return cand, events


def _index_signal(frames: dict, panel: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for ind, df in frames.items():
        x = df.copy()
        x["ret"] = x["close"].pct_change()
        x["dd"] = x["close"] / x["close"].rolling(250, min_periods=200).max() - 1
        vol20 = x["ret"].rolling(20, min_periods=15).std()
        x["vol_pct"] = vol20.rolling(500, min_periods=250).apply(
            lambda a: (a <= a[-1]).sum() / len(a), raw=True)
        x["signal"] = (x["dd"] <= -0.35) & (x["dd"] > -0.50) & (x["vol_pct"] > 0.66)
        for h in (20, 60):
            x[f"fwd{h}"] = x["close"].shift(-(h + 1)) / x["close"].shift(-1) - 1 - COST
        x["industry"] = ind
        rows.append(x[["date", "industry", "signal", "fwd20", "fwd60"]])
    p = pd.concat(rows, ignore_index=True).merge(panel, on=["date", "industry"], how="left")
    sig = p[p["signal"] & p["istate"].notna()].copy()
    sig["fresh"] = sig["iage"] <= FRESH
    return sig


def _period_of(d: pd.Series) -> pd.Series:
    return np.where(d < "2020-01-01", "early(≤2019)",
                    np.where(d < "2023-01-01", "mid(2020–2022)", "late(2023–2026)"))


def main() -> None:
    panel, frames = _state_panel()
    cand, events = _production(panel)
    idx_sig = _index_signal(frames, panel)
    cand["period"] = _period_of(cand["date"])
    events["period"] = _period_of(events["date"])
    idx_sig["period"] = _period_of(idx_sig["date"])

    keys = ["istate", "fresh"]
    out = {
        "meta": {
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "fresh_days": FRESH,
            "cost_bp": COST * 1e4,
            "definition": {
                "state_machine": "app.services.market_lifecycle.Lifecycle, θ=25%, 因果重放",
                "industry_index": "analysis/etf_intraday.py::REP_INDEX（20 个行业代表指数）",
                "candidate_signal": ("etf_watch CANDIDATE：dd52∈(−50%,−35%]、vol_pct>66%、"
                                     "市场门 R3、成交额 F6；候选日次日收盘进场"),
                "event": "候选段首 + 同行业 60 个交易日冷却",
                "forward": "信号日 t → t+1 收盘进场，持有 5/20/60 日，扣双边 6bp",
                "fresh": f"age_days ≤ {FRESH}（进入当前五态后的交易日数）",
                "bootstrap": "按自然月重采样 500 次，非逐日 t（同日多行业强相关）",
            },
            "caveats": [
                ("生产候选 2018–2026 共 569 行 / 40 个段首事件；按状态×新鲜度切分后，"
                 "事件层底部形成新鲜仅 2 个、顶部形成新鲜 3 个 —— 小样本格只给方向，不能当规则。"),
                ("候选收益用当时 best_symbol 的复权 close；ETF 池为当前在市标的，"
                 "生存者偏差未消除。"),
                ("行业指数历史从 2005–2016 不等开始（REP_INDEX 各指数不同）；生命周期状态"
                 "在早期指数上的覆盖也不均匀。"),
                ("fresh_days=30 是经验阈值，不是状态机参数；20/30/45/60 敏感性见 "
                 "fresh_sensitivity，方向同号但幅度随阈值变化。"),
                ("指数口径信号与生产候选口径的位置定义不同（指数自身 dd vs ETF 合成净值 dd），"
                 "两者不能互相引用收益数字。"),
            ],
        },
        "candidate": {h: _cluster_stats(cand, h, keys) for h in ("fwd5", "fwd20", "fwd60")},
        "candidate_by_fresh": {
            h: _cluster_stats(cand, h, ["fresh"]) for h in ("fwd5", "fwd20", "fwd60")
        },
        "events": {h: _cluster_stats(events, h, keys) for h in ("fwd5", "fwd20", "fwd60")},
        "events_by_fresh": {
            h: _cluster_stats(events, h, ["fresh"]) for h in ("fwd5", "fwd20", "fwd60")
        },
        "candidate_by_period": _cluster_stats(cand, "fwd20", ["istate", "fresh", "period"]),
        "events_by_period": _cluster_stats(events, "fwd20", ["istate", "fresh", "period"]),
        "index_signal": {h: _cluster_stats(idx_sig, h, keys) for h in ("fwd20", "fwd60")},
        "index_signal_by_period": _cluster_stats(idx_sig, "fwd20", ["istate", "fresh", "period"]),
        "fresh_sensitivity": [],
        "state_only_candidate": _cluster_stats(cand, "fwd20", ["istate"]),
        "counts": {
            "candidate_rows": len(cand),
            "candidate_dates": [str(cand["date"].min())[:10], str(cand["date"].max())[:10]],
            "event_count": len(events),
            "event_fresh": int(events["fresh"].sum()),
            "index_signal_rows": len(idx_sig),
        },
    }
    for d in (10, 20, 30, 45, 60):
        c = cand.assign(fresh=cand["iage"] <= d)
        out["fresh_sensitivity"].append({
            "fresh_days": d,
            "candidate_fwd20": _cluster_stats(c, "fwd20", ["fresh"]),
            "candidate_bottom_forming": _cluster_stats(
                c[c["istate"] == "bottom_forming"], "fwd20", ["fresh"]),
            "candidate_downtrend": _cluster_stats(
                c[c["istate"] == "downtrend"], "fwd20", ["fresh"]),
        })

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
    print(f"candidate {len(cand)} rows / events {len(events)} / index signal {len(idx_sig)}")
    print("\n候选 20 日 · state × fresh：")
    for r in out["candidate"]["fwd20"]:
        print(f"  {r['istate']:15s} fresh={r['fresh']!s:5s} n={r['n']:4d} "
              f"mo={r['months']:3d} ind={r['industries']:2d} mean={r['mean_bp']:7.1f} "
              f"win={r['win_pct']:5.1f}% ci=[{r['ci_lo']:7.1f},{r['ci_hi']:7.1f}]")
    print("\n段首事件 20 日 · state × fresh：")
    for r in out["events"]["fwd20"]:
        print(f"  {r['istate']:15s} fresh={r['fresh']!s:5s} n={r['n']:3d} "
              f"mo={r['months']:2d} ind={r['industries']:2d} mean={r['mean_bp']:7.1f} "
              f"win={r['win_pct']:5.1f}% ci=[{r['ci_lo']:7.1f},{r['ci_hi']:7.1f}]")


if __name__ == "__main__":
    main()
