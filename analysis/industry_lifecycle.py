"""行业指数的生命周期五态：当前状态 + 因果重放的历史状态。

为什么单独一层：`etf_intraday.py` 的候选判定用的是行业 ETF 合成净值的
位置/波动（`etf_watch`），它回答「跌到了哪」；行业指数自身的五态机回答
「这个行业现在处在自己周期的哪一段、刚进入还是已经停在里面很久」。两者
不是同一把尺子，不能互相替代，也不能把五态直接当成买点（见
`docs/etf-industry-lifecycle-20261216.md`）。

口径：
  - 指数：`REP_INDEX` 里的 20 个行业代表指数（`etf_intraday.py` 指定）；
  - 状态机：`app.services.market_lifecycle.Lifecycle`，θ=25%，`with_stats=False`，
    逐日因果重放（`points` 只使用当日及以前已确认的极值）；
  - 历史：`backfill_20261117/index_daily_full.parquet` + 之后
    `kline_index_enriched/date=*/part.parquet` 的尾部；
  - `fresh`：进入当前状态后的交易日数 ≤ FRESH_DAYS。这是经验阈值（见研究报告
    的敏感性：20/45/60 日同号），不是状态机内置参数，页面必须标明「暂定」。
"""
from __future__ import annotations

import glob
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.market_lifecycle import DEFAULT_THRESHOLD, STATE_LABELS, Lifecycle

BACKFILL = ROOT / "data" / "backfill_20261117" / "index_daily_full.parquet"
PART_GLOB = str(ROOT / "data" / "kline_index_enriched" / "date=*" / "part.parquet")

FRESH_DAYS = 30


def load_index_frames(rep_index: dict[str, tuple[str, str]]) -> dict[str, pd.DataFrame]:
    """读 20 个行业指数的日线（长历史 + 尾部日分区），按行业名返回。

    只读一次底座与尾部，避免每个行业各扫一遍 20 个分区。
    """
    symbols = {sym for sym, _ in rep_index.values()}
    base = (pl.read_parquet(BACKFILL)
            .filter(pl.col("symbol").is_in(list(symbols)))
            .select(["symbol", "date", "close", "volume"])
            .with_columns(pl.col("date").cast(pl.Date),
                          pl.col("close").cast(pl.Float64),
                          pl.col("volume").cast(pl.Float64)))
    last = base["date"].max()
    extra: list[pl.DataFrame] = []
    for f in sorted(glob.glob(PART_GLOB)):
        day = str(f).split("date=")[1].split("\\")[0].split("/")[0]
        if day <= str(last):
            continue
        part = (pl.read_parquet(f)
                .filter(pl.col("symbol").is_in(list(symbols)))
                .select(["symbol", "date", "close", "volume"])
                .with_columns(pl.col("date").cast(pl.Date),
                              pl.col("close").cast(pl.Float64),
                              pl.col("volume").cast(pl.Float64)))
        if part.height:
            extra.append(part)
    full = pl.concat([base, *extra]) if extra else base
    full = full.unique(["symbol", "date"]).sort(["symbol", "date"])

    out: dict[str, pd.DataFrame] = {}
    for ind, (sym, _name) in rep_index.items():
        sub = full.filter(pl.col("symbol") == sym).select(["date", "close", "volume"]).to_pandas()
        if len(sub):
            sub["date"] = pd.to_datetime(sub["date"])
            out[ind] = sub.sort_values("date").reset_index(drop=True)
    return out


def _state_dict(name: str, symbol: str, lc: Lifecycle) -> dict:
    st = lc.state
    age = st.age_days
    return {
        "industry": name, "symbol": symbol, "available": True,
        "state": st.state, "state_label": st.label,
        "since": st.since, "age_days": age, "since_months": st.since_months,
        "stale": bool(st.stale),
        "as_of": lc.dates[-1], "last": round(float(lc.close[-1]), 3),
        "drawdown": round(st.drawdown, 4) if st.drawdown is not None else None,
        "bounce": round(st.bounce, 4) if st.bounce is not None else None,
        "toward_px": round(st.toward_px, 3) if st.toward_px is not None else None,
        "back_px": round(st.back_px, 3) if st.back_px is not None else None,
        "ref_date": st.ref_date, "ref_px": round(st.ref_px, 3) if st.ref_px is not None else None,
        "age_pct": st.age_pct,
        "fresh": bool(age is not None and age <= FRESH_DAYS and not st.stale),
    }


def current_states(rep_index: dict[str, tuple[str, str]],
                   *, frames: dict[str, pd.DataFrame] | None = None) -> dict[str, dict]:
    """每个行业的当前五态 + 状态年龄。数据不足 500 根时 available=False。"""
    frames = frames if frames is not None else load_index_frames(rep_index)
    out: dict[str, dict] = {}
    for ind, (sym, _name) in rep_index.items():
        df = frames.get(ind)
        if df is None or len(df) < 500:
            out[ind] = {"industry": ind, "symbol": sym, "available": False,
                        "reason": "行业指数历史不足 500 个交易日"}
            continue
        fr = pl.from_pandas(df[["date", "close", "volume"]].assign(date=df["date"].astype(str)))
        lc = Lifecycle(sym, fr.select(["date", "close", "volume"]),
                       DEFAULT_THRESHOLD, with_stats=False)
        out[ind] = _state_dict(ind, sym, lc)
    return out


def replay_states(rep_index: dict[str, tuple[str, str]],
                  *, frames: dict[str, pd.DataFrame] | None = None) -> pd.DataFrame:
    """逐日重放的历史状态面板：date, industry, state, age_days, since。"""
    frames = frames if frames is not None else load_index_frames(rep_index)
    rows: list[pd.DataFrame] = []
    for ind, (sym, _name) in rep_index.items():
        df = frames.get(ind)
        if df is None or len(df) < 500:
            continue
        fr = pl.from_pandas(df[["date", "close", "volume"]].assign(date=df["date"].astype(str)))
        lc = Lifecycle(sym, fr.select(["date", "close", "volume"]),
                       DEFAULT_THRESHOLD, with_stats=False)
        if len(lc.points) != len(lc.dates):
            continue
        ages = np.arange(len(lc.points)) - np.array([p.since_index for p in lc.points])
        rows.append(pd.DataFrame({
            "date": pd.to_datetime(lc.dates), "industry": ind,
            "state": [p.state for p in lc.points],
            "age_days": ages,
        }))
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(
        columns=["date", "industry", "state", "age_days"])


def resolve(state: dict | None, *, fresh_days: int = FRESH_DAYS) -> dict:
    """把五态 + 状态年龄翻成分辨率标签（纯函数，便于测试与页面统一口径）。

    证据来源 `_diag_etf_industry_lifecycle_result.json`：
      - 高分辨：候选信号落在「底部形成/下行 + 状态新鲜（≤fresh_days）」。
        候选层 20 日：底部形成新鲜 n=124/均值 +651bp/胜率 74%；
        下行新鲜 n=146/+1019bp/胜率 90%；事件层 26 个新鲜事件均值 +1068bp。
      - 状态陈旧：同一组状态的年龄 > fresh_days。底部形成陈旧 n=23/
        −753bp/胜率 9%；下行陈旧 +119bp/胜率 45%，late(2023–2026) 只剩 +25bp。
      - 顶部形成：指数口径的位置×波动信号在顶部形成且新鲜时均值为负
        （n=265/−751bp，95% CI 上沿 +25bp，方向性判断而非严格显著）；
        候选口径样本仅 29 条且近期转弱 → 不升级为可执行。
      - 上行：候选口径仅 10 条（均在 late 2023–2026，均值 −487bp），与指数口径方向相反
        ⇒ 样本冲突，只观察。
    """
    if not state or not state.get("available"):
        return {"tier": "—", "label": "无五态", "fresh": False,
                "reason": (state or {}).get("reason") or "行业指数历史不足"}
    st = state.get("state")
    raw_label = STATE_LABELS.get(st, st)
    label = state.get("state_label") or raw_label
    # 状态机把超期结构（stale）的 label 改写为「区间」，但 state 仍是原态；
    # 说明文字要把原态写出来，否则「底部形成陈旧」的历史同格证据对不上显示的区间。
    stale = bool(state.get("stale"))
    display = raw_label if stale and raw_label != label else label
    stale_note = "（结构过期读作区间）" if stale and display != label else ""
    age = state.get("age_days")
    # 阈值由参数决定，不读 state["fresh"]：否则改 fresh_days 时旧标记会让参数失效。
    fresh = bool(age is not None and age <= fresh_days and not stale)
    age_txt = f"状态持续 {age} 个交易日" if age is not None else "状态持续时长未知"
    if st in ("bottom_forming", "downtrend"):
        if fresh:
            return {"tier": "A", "label": "高分辨", "fresh": True,
                    "reason": f"{display}{stale_note} · {age_txt}（≤{fresh_days}，状态新鲜）"}
        why = (f">{fresh_days}，历史同格转弱/为负"
               if age is not None and age > fresh_days else "结构过期，按区间读")
        return {"tier": "C", "label": "状态陈旧", "fresh": False,
                "reason": f"{display}{stale_note} · {age_txt}（{why}）"}
    if st == "top_forming":
        return {"tier": "B", "label": "顶部形成", "fresh": fresh,
                "reason": f"{display}{stale_note} · {age_txt}（指数口径同格均值为负，候选口径样本薄）"}
    if st == "uptrend":
        return {"tier": "B", "label": "上行样本冲突", "fresh": fresh,
                "reason": f"{display}{stale_note} · {age_txt}（候选口径仅 10 条且为负，与指数口径相反）"}
    return {"tier": "—", "label": display or "区间", "fresh": fresh,
            "reason": f"{display} · {age_txt}（无方向证据）"}
