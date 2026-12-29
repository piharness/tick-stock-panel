"""ETF 底部高波短交易：T 日盘后信号池 + 前向账本。

本模块只读已有 ``etf_lifecycle/latest.json`` 的五态（与 /lifecycle 页面同源），
再按 ``daily_adj`` 计算 20 日波动 500 日分位、当日涨跌和全市场 20 日均额连降。
状态机、复权层和市场环境不在本模块重算，避免出现第二个五态口径。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import polars as pl

from app.services import etf_adjust
from app.services import etf_short_trade_forward as fwd

BJT = timezone(timedelta(hours=8))
SCHEMA_VERSION = 1
MIN_VOL_PCT = 0.66
DAY_RET_MIN = -0.02
DAY_RET_MAX = -0.01
A20_DOWN_DAYS = 5
EVIDENCE_PATH = Path(__file__).with_name("etf_short_trade_evidence.json")
STATE_LABELS = {
    "bottom_forming": "底部形成",
    "downtrend": "下行",
    "range": "区间",
    "top_forming": "顶部形成",
    "uptrend": "上行",
}

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[str, dict]] = {}


class SnapshotUnavailableError(RuntimeError):
    """快照输入未对齐或缺失；页面应显示未就绪，而不是拼一个旧池。"""


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _as_bjt(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(BJT)
    return now.astimezone(BJT) if now.tzinfo else now.replace(tzinfo=BJT)


def _latest_file(data_dir: Path) -> Path:
    return data_dir / "etf_lifecycle" / "latest.json"


def _read_latest(data_dir: Path) -> dict:
    path = _latest_file(data_dir)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise SnapshotUnavailableError("ETF 五态快照缺失；先跑 analysis/etf_lifecycle.py") from exc
    except (OSError, UnicodeError) as exc:
        raise SnapshotUnavailableError(f"ETF 五态快照不可读: {exc}") from exc
    try:
        latest = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SnapshotUnavailableError("ETF 五态快照不是合法 JSON") from exc
    if not isinstance(latest, dict) or not latest.get("as_of") or not isinstance(latest.get("items"), list):
        raise SnapshotUnavailableError("ETF 五态快照缺少 as_of/items")
    return latest


def _load_adj(data_dir: Path) -> pl.DataFrame:
    if not (data_dir / "etf_lifecycle" / "daily_adj.parquet").exists():
        raise SnapshotUnavailableError("ETF 拆分复权层缺失；先跑 etf_lifecycle 或 etf_adjust")
    adj = etf_adjust.load_adjusted(data_dir)
    if adj.is_empty():
        raise SnapshotUnavailableError("ETF 日K为空")
    return adj.select(["symbol", "date", "open", "high", "low", "close", "volume"]).with_columns(
        pl.col("date").cast(pl.String).str.slice(0, 10)
    )


def _last_date(adj: pl.DataFrame) -> str:
    value = adj.select(pl.col("date").max()).item()
    if not value:
        raise SnapshotUnavailableError("ETF 日K缺少日期")
    return str(value)


def _market(regime: pl.DataFrame, as_of: str) -> dict:
    frame = (
        regime.select(["date", "total_amount"])
        .with_columns(pl.col("date").cast(pl.String).str.slice(0, 10), pl.col("total_amount").cast(pl.Float64))
        .drop_nulls("total_amount")
        .unique(subset=["date"], keep="last")
        .sort("date")
    )
    if frame.is_empty():
        raise SnapshotUnavailableError("regime_history 为空")
    frame = frame.with_columns(
        pl.col("total_amount").rolling_mean(20, min_samples=20).alias("a20"),
        pl.col("total_amount").rolling_mean(60, min_samples=60).alias("a60"),
    )
    row = frame.filter(pl.col("date") == as_of)
    if row.is_empty():
        raise SnapshotUnavailableError(f"regime_history 未到 {as_of}")
    a20 = row.select("a20").item()
    a60 = row.select("a60").item()
    total = row.select("total_amount").item()
    if a20 is None or a60 is None or float(a60) <= 0:
        raise SnapshotUnavailableError(f"regime_history 均额不足 {as_of}")
    tail = frame.filter(pl.col("date") <= as_of).select("a20").tail(100).to_series().to_list()
    streak = 0
    for i in range(len(tail) - 1, 0, -1):
        prev, cur = tail[i - 1], tail[i]
        if prev is None or cur is None or not (cur < prev):
            break
        streak += 1
    return {
        "as_of": as_of,
        "total_amount": float(total),
        "a20": float(a20),
        "a60": float(a60),
        "ratio": float(a20) / float(a60),
        "a20_down_streak": streak,
        "shrink5": streak >= A20_DOWN_DAYS,
    }


def _features(adj: pl.DataFrame, symbols: list[str], as_of: str) -> pl.DataFrame:
    """20 日波动在 500 日窗口的百分位；与 pandas rolling.rank(pct=True) 同口径。"""
    if not symbols:
        return pl.DataFrame()
    frame = (
        adj.filter(pl.col("symbol").is_in(symbols))
        .filter(pl.col("date") <= as_of)
        .filter((pl.col("close") > 0) & (pl.col("volume") > 0))
        .unique(subset=["symbol", "date"], keep="last")
        .sort(["symbol", "date"])
        .with_columns(pl.col("close").pct_change().over("symbol").alias("ret"))
        .with_columns(
            pl.col("ret").rolling_std(20, min_samples=15).over("symbol").alias("vol20")
        )
        .with_columns(
            (
                pl.col("vol20").rolling_rank(500, min_samples=250, method="average").over("symbol")
                / pl.col("vol20").is_not_null().cast(pl.Int64).rolling_sum(500, min_samples=250).over("symbol")
            ).alias("volpct")
        )
    )
    return frame.filter(pl.col("date") == as_of).select(
        ["symbol", "ret", "volpct", "close"]
    )


def _amount20(adj: pl.DataFrame, symbols: list[str], as_of: str) -> dict[str, float]:
    """最近 20 个交易日现货成交额均值（缺失日按 0）；与证据脚本同口径。"""
    if not symbols:
        return {}
    dates = sorted(
        adj.filter(pl.col("date") <= as_of).select("date").unique().get_column("date").to_list()
    )[-20:]
    frame = (
        adj.filter(pl.col("symbol").is_in(symbols) & pl.col("date").is_in(dates))
        .filter((pl.col("close") > 0) & (pl.col("volume") > 0))
        .unique(subset=["symbol", "date"], keep="last")
        .with_columns((pl.col("close") * pl.col("volume")).alias("amount"))
        .group_by("symbol")
        .agg((pl.col("amount").sum() / 20.0).alias("amt20"))
    )
    return {str(r["symbol"]): float(r["amt20"]) for r in frame.iter_rows(named=True)}


def _select_theme_liquidity(candidates: list[dict], amounts: dict[str, float]) -> list[dict]:
    """同主题只留 20 日均额最大的一只；缺失主题时按自身 symbol 分组。"""
    best: dict[str, tuple[tuple[float, str], dict]] = {}
    for it in candidates:
        sym = str(it.get("symbol") or "")
        if not sym:
            continue
        theme = str(it.get("theme") or sym)
        amt = amounts.get(sym)
        rank = (amt if amt is not None else -1.0, sym)
        if theme not in best or rank > best[theme][0]:
            best[theme] = (rank, it)
    return [v[1] for v in best.values()]


def _load_evidence() -> dict | None:
    try:
        return json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def _stamp(data_dir: Path) -> str:
    latest_path = _latest_file(data_dir)
    try:
        latest_raw = latest_path.read_bytes()
    except OSError as exc:
        raise SnapshotUnavailableError("ETF 五态快照缺失") from exc
    parts = [f"schema={SCHEMA_VERSION}", hashlib.sha256(latest_raw).hexdigest()]
    for path in (
        data_dir / "etf_lifecycle" / "daily_adj.parquet",
        data_dir / "regime_history" / "part.parquet",
        fwd.ledger_path(data_dir),
        EVIDENCE_PATH,
    ):
        try:
            st = path.stat()
            parts.append(f"{path.name}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append(f"{path.name}:missing")
    return "|".join(parts)


def build_snapshot(data_dir: str | Path, *, now: datetime | None = None) -> dict[str, Any]:
    """按当前数据日计算池；同时幂等登记信号、结算到期的前向记录。"""
    started = time.time()
    ts = _as_bjt(now)
    root = Path(data_dir)
    latest = _read_latest(root)
    as_of = str(latest["as_of"])
    items = latest["items"]
    if not items:
        raise SnapshotUnavailableError("ETF 五态快照没有标的")
    adj = _load_adj(root)
    adj_max = _last_date(adj)
    if adj_max != as_of:
        raise SnapshotUnavailableError(f"ETF 五态 {as_of} 与日K {adj_max} 不一致；等待 ETF 五态更新")
    if not (root / "regime_history" / "part.parquet").exists():
        raise SnapshotUnavailableError("regime_history 缺失；无法判断全市场缩量")
    regime = pl.read_parquet(root / "regime_history" / "part.parquet", columns=["date", "total_amount"])
    market = _market(regime, as_of)

    symbols = [str(it.get("symbol")) for it in items if it.get("symbol")]
    features = _features(adj, symbols, as_of)
    amounts = _amount20(adj, symbols, as_of)
    feature_map = {
        str(r["symbol"]): r
        for r in features.iter_rows(named=True)
    }
    fresh_items = [
        it
        for it in items
        if not it.get("data_stale") and it.get("last_date") == as_of and it.get("symbol")
    ]
    state_bottom = [it for it in fresh_items if it.get("state") == "bottom_forming" and it.get("symbol") in feature_map]
    high_vol = [
        it
        for it in state_bottom
        if (feature_map[str(it["symbol"])].get("volpct") or 0) > MIN_VOL_PCT
    ]
    day_drop = [
        it
        for it in high_vol
        if (ret := feature_map[str(it["symbol"])].get("ret")) is not None
        and DAY_RET_MIN < float(ret) < DAY_RET_MAX
    ]
    selected_day_drop = _select_theme_liquidity(day_drop, amounts)
    pool: list[dict] = []
    if market["shrink5"]:
        for it in sorted(selected_day_drop, key=lambda r: str(r.get("symbol"))):
            f = feature_map[str(it["symbol"])]
            pool.append(
                {
                    "symbol": str(it["symbol"]),
                    "name": it.get("name"),
                    "theme": it.get("theme"),
                    "category": it.get("category"),
                    "state": it.get("state"),
                    "state_label": STATE_LABELS.get(str(it.get("state")), it.get("state_label")),
                    "stale": bool(it.get("stale")),
                    "since": it.get("since"),
                    "age_days": it.get("age_days"),
                    "close": f.get("close"),
                    "day_chg": f.get("ret"),
                    "volpct": f.get("volpct"),
                    "drawdown": it.get("drawdown"),
                    "ret_60d": it.get("ret_60d"),
                    "amount": it.get("amount"),
                    "amt20": amounts.get(str(it["symbol"])),
                    "market_a20": market["a20"],
                    "market_a60": market["a60"],
                    "market_ratio": market["ratio"],
                    "market_streak": market["a20_down_streak"],
                    "signal_date": as_of,
                    "entry_plan": fwd.ENTRY_PLAN,
                    "tp_pct": fwd.TP_PCT,
                    "sl_pct": fwd.SL_PCT,
                    "max_hold_days": fwd.MAX_HOLD_DAYS,
                }
            )

    fwd.record_signals(root, as_of, pool, now=ts)
    ledger = fwd.read_ledger(root)
    signal_symbols = sorted({str(r.get("symbol")) for r in ledger["signals"] if r.get("symbol")})
    bars, all_dates = fwd.bars_from_adj(adj, signal_symbols)
    fwd.settle_signals(root, bars=bars, all_dates=all_dates, now=ts)
    forward = fwd.build_view(root, bars=bars, all_dates=all_dates)

    rules = {
        "universe": "股票型 ETF；池与 /lifecycle 当前快照一致（名称过滤、≥500 根、近 60 日年化波动≥25%）。",
        "entry": [
            "ETF 自身五态 = 底部形成（份额拆分前复权，θ=25%）",
            "20 日收益波动在最近 500 个交易日中的分位 >66%",
            "全市场成交额 20 日均额连续 5 个交易日下降",
            "当日涨跌 -2% < 涨跌幅 < -1%",
            "同一主题只取 20 日均额最大的 ETF",
            "不设回撤过滤",
        ],
        "timing": "T 日盘后计算；T+1 开盘买入。T 日收盘只作信号，不作成交价。",
        "exit": "止盈 +5%、止损 -5%、最多持有 20 个交易日；同日双向按止损侧，跳空按开盘价。",
        "cost_bp": 15,
        "selection": "同主题只取 20 日均额最大的 ETF；20 日均额=最近 20 个交易日成交额之和/20（缺失日按 0）；未额外设最新日成交额门槛。",
        "ranking": "不评分、不跨主题排序；每个主题只保留 20 日均额最大的一只，等权，不是买入优先级。",
        "execution": "本页只给信号池和前向账本，不显示仓位、股数、限价、委托或账户结算。",
        "evidence_scope": "历史证据按同主题 20 日均额筛选重算（741 笔完成）；退出结构在全部信号上重跑 864 组网格（拆分复权修复后），未按筛选后子集重新优化；历史样本未套用当前 60 日低波过滤。",
    }
    meta = {
        "built_at": ts.isoformat(timespec="seconds"),
        "elapsed_s": round(time.time() - started, 3),
        "stamp": _stamp(root),
        "schema_version": SCHEMA_VERSION,
    }
    snapshot = {
        "version": SCHEMA_VERSION,
        "as_of": as_of,
        "next_entry": "T+1 开盘",
        "market": market,
        "funnel": {
            "universe": len(items),
            "fresh": len(fresh_items),
            "with_features": len(feature_map),
            "state_bottom": len(state_bottom),
            "high_vol": len(high_vol),
            "day_drop": len(day_drop),
            "after_liquidity": len(selected_day_drop),
            "market_gate": bool(market["shrink5"]),
            "final": len(pool),
        },
        "pool": pool,
        "rules": rules,
        "evidence": _load_evidence(),
        "forward_ledger": forward,
        "data_quality": {
            "lifecycle_as_of": as_of,
            "lifecycle_generated_at": latest.get("generated_at"),
            "daily_adj_as_of": adj_max,
            "regime_as_of": market["as_of"],
            "lifecycle_items": len(items),
            "lifecycle_data_stale": sum(1 for it in items if it.get("data_stale")),
            "lifecycle_structural_stale": sum(1 for it in items if it.get("stale")),
            "pool_stale": sum(1 for r in pool if r.get("stale")),
        },
        "meta": meta,
        "rule_version": fwd.RULE_VERSION,
    }
    return snapshot


def get_snapshot(data_dir: str | Path, *, now: datetime | None = None, force: bool = False) -> dict[str, Any]:
    """内存缓存按内容指纹失效；缓存命中不重算，也不重复登记。"""
    root = Path(data_dir)
    stamp = _stamp(root)
    key = str(root.resolve())
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if not force and hit and hit[0] == stamp:
            return hit[1]
        snapshot = build_snapshot(root, now=now)
        snapshot["meta"]["stamp"] = _stamp(root)
        _CACHE[key] = (snapshot["meta"]["stamp"], snapshot)
        return snapshot


def refresh_snapshot(data_dir: str | Path, *, now: datetime | None = None) -> dict[str, Any]:
    return get_snapshot(data_dir, now=now, force=True)
