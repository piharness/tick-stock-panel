"""股票型 ETF 生命周期快照产出（/etf-lifecycle 页面的唯一数据源）。

产出 `data/etf_lifecycle/latest.json`：
  - market：上证与中证有色的当前五态（大盘 vs 行业，两者可以背离）
  - distribution：全部股票型 ETF 的状态分布
  - items：每只 ETF 的状态 + 距本轮低点/高点 + 距确认幅度（页面表格与详情）
  - takeprofit：五态 × 日内涨幅阈值的实测收益（会话结论，已扣 2bp）

口径：
  - 状态用每只 ETF 自身不复权收盘价跑 market_lifecycle.Lifecycle（θ=25%，band=10%，确认=25%），
    `confirmed_index` 因果重放，无前视。
  - 距底部 = 最新收盘 / 本轮低点 − 1；距确认 = toward_px / 最新收盘 − 1。
  - 只保留股票型：剔除债/货币/现金理财/跨境/商品，以及用户明确不要的红利与银行。

数据源：`data/etf_lifecycle/daily.parquet`（sina 日K 合并，首次由
`analysis/_scratch_fetch_all_etf_daily.py` 拉取；缺失时本脚本会提示先跑它）。
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, "backend")

import polars as pl  # noqa: E402

from app.services.market_lifecycle import (  # noqa: E402
    DEFAULT_THRESHOLD, Lifecycle, STATE_LABELS, _load,
)

DAILY = Path("data/etf_lifecycle/daily.parquet")
META = Path("data/instruments_etf/instruments_etf.parquet")
OUT_DIR = Path("data/etf_lifecycle")
STATE_ORDER = ["bottom_forming", "downtrend", "range", "top_forming", "uptrend"]

# 剔除口径：非股票型 + 用户不要的风格（红利、银行）
EXCLUDE = "债|国开|政金|短融|信用|转债|货币|现金|理财|保证金|存单|黄金|白银|豆粕|原油|能源化工|有色期货|港|恒生|H股|纳指|纳斯达克|标普|日经|德国|法国|中概|海外|亚太|MSCI|美国|东南亚|沙特|越南|全球|红利|银行"

# 会话内实测：日内最高涨幅达到 x 时卖在 x、基准收盘、扣 2bp（2024-01~2026-12，25 只主流 ETF）
TAKEPROFIT = {
    "as_of": "2024-01-01~2026-12-11",
    "universe": "25 只主流股票类 ETF",
    "cost_bp": 2.0,
    "grid": [
        {"x": 0.02, "uptrend": -10.7, "top_forming": -23.9, "bottom_forming": -76.2, "downtrend": -58.5},
        {"x": 0.03, "uptrend": 0.8, "top_forming": -31.2, "bottom_forming": -107.9, "downtrend": -67.5},
        {"x": 0.04, "uptrend": 7.9, "top_forming": -28.0, "bottom_forming": -175.3, "downtrend": -95.0},
        {"x": 0.05, "uptrend": 32.9, "top_forming": -71.8, "bottom_forming": -270.8, "downtrend": -60.7},
        {"x": 0.06, "uptrend": 75.5, "top_forming": -43.1, "bottom_forming": -264.7, "downtrend": -22.2},
    ],
    "rule": {"state": "uptrend", "x": 0.06, "bp": 75.5, "t": 2.77, "n": 132,
             "note": "唯一在两个独立样本里都稳健为正的档位；5% 只有 +32.9bp、t=1.76，不够稳"},
    "caveat": "只止盈不止损时胜率天然偏高，这里给的是 bp/笔与 t 值；信号是条件期望，不是收益承诺",
}


def _classify() -> pl.DataFrame:
    df = pl.read_parquet(META)
    n = pl.col("name")
    keep = ~n.str.contains(EXCLUDE)
    return df.filter(keep).select(["symbol", "name"])


def _index_state(symbol: str, fallback_frame: pl.DataFrame | None = None) -> dict:
    frame = fallback_frame if fallback_frame is not None else _load(Path("data"), symbol)
    if frame is None or frame.height < 500:
        return {"symbol": symbol, "available": False}
    lc = Lifecycle(symbol, frame.select(["date", "close", "volume"])
                   if "volume" in frame.columns else frame, DEFAULT_THRESHOLD, with_stats=False)
    st = lc.state
    now = float(lc.close[-1])
    return {
        "symbol": symbol,
        "available": True,
        "state": st.state,
        "label": STATE_LABELS.get(st.state, st.state),
        "since": st.since,
        "age_days": st.age_days,
        "last": round(now, 3),
        "dist_from_low": round(now / st.run_low - 1, 4) if st.run_low else None,
        "drawdown": round(now / st.run_high - 1, 4) if st.run_high else None,
        "toward_pct": round(st.toward_px / now - 1, 4) if st.toward_px else None,
    }


def _nonferrous_index() -> pl.DataFrame | None:
    cache = Path("data/etf_lifecycle/idx_000819.parquet")
    if cache.exists():
        return pl.read_parquet(cache).select(["date", "close", "volume"])
    try:
        sys.path.insert(0, "D:/DSH/_vendor_ak")
        import akshare as ak  # noqa: PLC0415
        raw = ak.index_zh_daily_sina(symbol="sh000819")
        fr = pl.from_pandas(raw).with_columns(
            pl.col("date").cast(pl.Utf8).str.slice(0, 10)
        ).select(["date", "close", "volume"]).with_columns(pl.col("close").cast(pl.Float64))
        cache.parent.mkdir(parents=True, exist_ok=True)
        fr.write_parquet(cache)
        return fr
    except Exception:  # noqa: BLE001
        return None


def main() -> None:
    if not DAILY.exists():
        raise SystemExit(
            f"缺少 {DAILY}：先跑 backend/.venv/Scripts/python.exe analysis/_scratch_fetch_all_etf_daily.py"
        )
    meta = _classify()
    raw = pl.read_parquet(DAILY).join(meta, on="symbol", how="inner")
    raw = raw.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    raw = raw.filter((pl.col("close") > 0) & (pl.col("volume") > 0)).sort(["symbol", "date"])
    print(f"股票型 ETF {meta.height} 只，日K 命中 {raw['symbol'].n_unique()} 只")

    items, short = [], 0
    for sym, sub in raw.group_by("symbol", maintain_order=True):
        sym = sym[0] if isinstance(sym, tuple) else sym
        sub = sub.sort("date")
        if sub.height < 500:
            short += 1
            continue
        try:
            lc = Lifecycle(sym, sub.select(["date", "close", "volume"]), DEFAULT_THRESHOLD, with_stats=False)
        except Exception:  # noqa: BLE001
            short += 1
            continue
        st = lc.state
        now = float(lc.close[-1])
        if not st.run_low or not st.run_high:
            continue
        prev = float(lc.close[-2]) if len(lc.close) > 1 else now
        items.append({
            "symbol": sym,
            "name": meta.filter(pl.col("symbol") == sym)["name"][0],
            "state": st.state,
            "state_label": STATE_LABELS.get(st.state, st.state),
            "since": st.since,
            "age_days": st.age_days,
            "last": round(now, 3),
            "day_chg": round(now / prev - 1, 4) if prev else None,
            "dist_from_low": round(now / st.run_low - 1, 4),
            "drawdown": round(now / st.run_high - 1, 4),
            "toward_pct": round(st.toward_px / now - 1, 4) if st.toward_px else None,
            "stale": bool(st.stale),
            "bars": sub.height,
            "first": lc.dates[0],
        })

    items.sort(key=lambda r: (STATE_ORDER.index(r["state"]) if r["state"] in STATE_ORDER else 9,
                              r["dist_from_low"]))
    dist = {k: sum(1 for i in items if i["state"] == k) for k in STATE_ORDER}
    as_of = max((i["first"] for i in items), default="") and raw["date"].max()

    payload = {
        "as_of": as_of,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "coverage": {
            "classified": meta.height,
            "fetched": raw["symbol"].n_unique(),
            "computed": len(items),
            "insufficient": short,
        },
        "market": {
            "sse": _index_state("000001.SH"),
            "nonferrous": _index_state("000819.SH", _nonferrous_index()),
        },
        "distribution": dist,
        "states": {k: STATE_LABELS[k] for k in STATE_ORDER},
        "takeprofit": TAKEPROFIT,
        "items": items,
        "caveats": [
            "状态按每只 ETF 自身不复权收盘价计算（θ=25%），除息跳空小于阈值，不影响 25% 级反转判定",
            "距本轮低点小 = 反弹得少，不等于会涨；本表是结构位置，不是买入信号",
            "同一波反弹会在同一天把大批 ETF 批量推入底部形成（2026-11-27/30 共 275 只），标签本身区分度低",
            "上市不足 500 个交易日的 ETF 无法判定状态，已计入 insufficient",
        ],
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "latest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"写入 {OUT_DIR/'latest.json'}：{len(items)} 只，as_of={as_of}，分布={dist}")


if __name__ == "__main__":
    main()
