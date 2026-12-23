"""低位潜伏 —— 用个股五态机找「低位 + 接近状态切换」的观察池。

页面 `/low-position` 的唯一数据源。它回答四件事：

1. **市场五态时钟**：指数五态（生命周期页同一套 `Lifecycle`） + 全市场个股五态分布 +
   出清进度谱 + 底部事件判定（H2 20 日翻回率）。指数是权重层的投影，个股宽度才是
   多数股票的位置——两者背离时以个股五态为主、指数只作背景。
2. **潜伏阶段**：个股 `stock_state_progress` 的五态分段里取三段——
   - `dt_ready` 左侧临界：仍在「下行」，但距转入「底部形成」（自低点 +10%）≤3pp；
   - `bf_early` 底部早段：已在「底部形成」，距 +25% 上行确认 >5pp；
   - `bf_ready` 确认前夜：已在「底部形成」，距 +25% 上行确认 ≤5pp。
   每行给出 `gap_pp`（再涨几个百分点触发下一状态）、状态年龄、前低参考跌幅、
   250 日回撤、5/20 日收益、成交额/换手/市值与「今日涨停」标记。
3. **历史基线**：`data/low_position/baseline.json`（`scripts/low_position_baseline.py`
   生成）按分段回放 5/20/60 日收益中位、胜率、全样本对照、回撤分桶与年度稳定性。
   缺失时页面显示「未验证」，不补零。
4. **质量/估值体检**（`low_position_value.py`）：当前截面的行业核心/好公司/好价格
   标签与质量分、估值分、ROE、PE_TTM、PB；只作描述性列，**不参与候选/排序**。

纪律：
- 五态机口径与 `analysis/build_stock_state_history.py` 一致（复权价、θ=25%、
  band=0.4θ、只跑历史 ≥500 日的股票、逐日因果重放）；本模块只读进度与行情，不重算五态。
- 只摆事实与历史基线，**不输出买卖判定**。`gap_pp` 是状态机出口的距离，不是收益预测。
- ST / 退市整理（简称以 ST、*ST 开头或含「退」）不进入候选；`as_of` 与进度文件对齐，
  指标滞后时在 `data.metrics_as_of` 如实标出。
"""
from __future__ import annotations

import bisect
import json
import logging
import math
import os
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import polars as pl

from app.services import (
    lifecycle_board,
    low_position_growth,
    low_position_normalized,
    low_position_value,
    market_lifecycle,
    stock_state,
)

logger = logging.getLogger(__name__)

#: 与 `analysis/build_stock_state_history.py` 的 THRESHOLD 保持一致（θ=25%）。
STOCK_STATE_THETA = 0.25
STOCK_STATE_BAND = market_lifecycle.FORMING_BAND_K * STOCK_STATE_THETA

#: 页面主轴：三个「低位潜伏」分段（与 stock_state.SEGMENTS 的 key 对齐）。
STAGES: tuple[str, ...] = ("dt_ready", "bf_early", "bf_ready")
_STAGE_LABELS = dict(stock_state.SEGMENTS)
STAGE_META: dict[str, dict[str, str]] = {
    "dt_ready": {
        "key": "dt_ready",
        "label": "左侧临界",
        "source_label": _STAGE_LABELS.get("dt_ready", "下行 · 距转入 ≤3pp"),
        "next_state": "bottom_forming",
        "next_label": "转入底部形成",
        "rule": "下行态，自低点反弹约 7%~10%，距「转入底部形成」（+10% 反弹带）≤3pp",
        "note": "最早、也最不确认：可能只是下跌中继的反弹；全窗口 20/60 日中位为正，但 2026 年 20 日中位转负（见分年度基线）。",
    },
    "bf_early": {
        "key": "bf_early",
        "label": "底部早段",
        "source_label": _STAGE_LABELS.get("bf_early", "底部形成 · 早段"),
        "next_state": "uptrend",
        "next_label": "上行确认",
        "rule": "底部形成态（进入门槛为自低点反弹 ≥10%），距 +25% 上行确认 >5pp",
        "note": "样本最多；含进入后回落到低点附近、但尚未跌破前低的失败反弹（反弹幅度约 0%~20%），20 日中位接近全样本。",
    },
    "bf_ready": {
        "key": "bf_ready",
        "label": "确认前夜",
        "source_label": _STAGE_LABELS.get("bf_ready", "底部形成 · 距上行确认 ≤5pp"),
        "next_state": "uptrend",
        "next_label": "上行确认",
        "rule": "底部形成态，距 +25% 上行确认 ≤5pp（自低点反弹 ≥20%）",
        "note": "确认度最高、位置也最高；进入当日可能已越过 +25% 线（gap ≤0，次日确认）。",
    },
}

#: 250 日回撤分桶（与 baseline 脚本的 DRAWDOWN_BUCKETS 对齐）。
DRAWDOWN_BUCKETS: tuple[tuple[str, str], ...] = (
    ("dd<=-40", "回撤 ≥40%"),
    ("-40<dd<=-25", "回撤 25%~40%"),
    ("-25<dd<=-10", "回撤 10%~25%"),
    ("dd>-10", "回撤 <10%"),
)

_TRAIL_DAYS = 250
_MIN_TRAIL_SAMPLES = 60
_STAMP_RECENT_PARTITIONS = 6
# 输入指纹已覆盖进度/事件文件与最近行情分区；数据变化先让 stamp 变。这里留足 TTL，
# 与 main.py 每 10 分钟的后台预热配合，避免稳定数据下反复重建 1–2s 的结果。
_CACHE_TTL = 900.0
_CACHE: dict[str, tuple[str, float, dict]] = {}
_CACHE_LOCK = threading.Lock()
_BUILD_LOCK = threading.Lock()


def invalidate_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _num(v: Any) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _is_st(name: str | None) -> bool:
    text = (name or "").strip().upper()
    return text.startswith("ST") or text.startswith("*ST") or "退" in text


def _board(symbol: str) -> str:
    code = str(symbol).split(".", 1)[0]
    suffix = str(symbol).split(".", 1)[-1].upper()
    if suffix == "BJ" or code.startswith(("8", "4", "920")):
        return "北交所"
    if code.startswith(("688", "689")):
        return "科创板"
    if code.startswith(("300", "301")):
        return "创业板"
    return "主板"


def _dd_bucket(v: float | None) -> str | None:
    if v is None:
        return None
    if v <= -0.40:
        return "dd<=-40"
    if v <= -0.25:
        return "-40<dd<=-25"
    if v <= -0.10:
        return "-25<dd<=-10"
    return "dd>-10"


def _trigger_pct(gap_pp: float | None, target: float, bounce: float | None) -> float | None:
    """gap_pp（自低点反弹还差几个百分点）→ 价格再涨百分比；target 为 θ(0.25) 或 band(0.10)。

    再涨 = (1 + target) / (1 + bounce) − 1；gap ≤ 0（已越过确认线）记 0；bounce 异常不给值。
    """
    if gap_pp is None:
        return None
    if gap_pp <= 0:
        return 0.0
    if bounce is None or bounce < 0:
        return None
    return round((1.0 + target) / (1.0 + bounce) - 1.0, 6)


def _stage_of(state: str, gap_pp: float | None) -> str | None:
    if state not in ("downtrend", "bottom_forming"):
        return None
    seg = stock_state._seg_key(state, gap_pp)  # 与 /lifecycle 个股明细同一分段规则
    return seg if seg in STAGES else None


def _state_dates(data_dir: Path) -> list[str]:
    p = data_dir / "stock_state_history.parquet"
    try:
        df = pl.read_parquet(p, columns=["date"])
    except (OSError, pl.exceptions.PolarsError):
        return []
    return [str(d) for d in df["date"].to_list()]


def _enriched_date_names(data_dir: Path) -> list[str]:
    """`kline_daily_enriched/date=*` 的目录名，升序；只用 scandir 的 d_type，不逐目录 stat。

    历史分区有 5000+ 个（2005 起）；在 Docker 绑定挂载上逐个 `part.parquet.is_file()` 要
    5~12s，而 `os.scandir` 读目录项只需 ~0.02s。调用方只在真正要读盘时对少数分区校验文件。
    """
    root = data_dir / "kline_daily_enriched"
    out: list[str] = []
    try:
        with os.scandir(root) as it:
            for entry in it:
                if entry.name.startswith("date=") and entry.is_dir():
                    out.append(entry.name)
    except OSError:
        return []
    out.sort()
    return out


def _enriched_dates_upto(data_dir: Path, as_of: str) -> list[date]:
    """`as_of` 及以前的 enriched 分区日期（不逐分区校验 part.parquet，读盘时再校验）。"""
    out: list[date] = []
    for name in _enriched_date_names(data_dir):
        day_text = name[5:]
        if day_text > as_of:
            continue
        try:
            out.append(date.fromisoformat(day_text))
        except ValueError:
            continue
    return out


def trailing_metrics(
    data_dir: Path, as_of: str, symbols: list[str] | None = None
) -> tuple[pl.DataFrame, str | None]:
    """最新交易日的 5/20 日收益、250 日高回撤、成交额/换手/市值。

    只读 `as_of` 及以前的 enriched 分区；`symbols` 给定时先按代码过滤（全市场 250 天
    约 137 万行，实测读取+滚动 ~0.3s）。返回 (frame, metrics_as_of)；无数据时返回空表。
    """
    dates = _enriched_dates_upto(data_dir, as_of)
    if not dates:
        return pl.DataFrame(), None
    # 只对真正要读的最近 250 个分区校验 part.parquet；逐目录 stat 在绑定挂载上很贵。
    take: list[date] = []
    for d in reversed(dates):
        if (data_dir / "kline_daily_enriched" / f"date={d.isoformat()}" / "part.parquet").is_file():
            take.append(d)
            if len(take) == _TRAIL_DAYS:
                break
    if not take:
        return pl.DataFrame(), None
    take.reverse()
    files = [str(data_dir / "kline_daily_enriched" / f"date={d.isoformat()}" / "part.parquet") for d in take]
    cols = [
        "symbol", "date", "close", "raw_close", "amount", "turnover_rate",
        "change_pct", "consecutive_limit_ups",
    ]
    try:
        lf = pl.scan_parquet(files)
        available = set(lf.collect_schema().names())
        use = [c for c in cols if c in available]
        if not {"symbol", "date", "close"}.issubset(use):
            return pl.DataFrame(), None
        lf = lf.select(use)
        if symbols is not None:
            wanted = [str(s).upper() for s in symbols]
            lf = lf.filter(pl.col("symbol").str.to_uppercase().is_in(wanted))
        df = lf.collect()
    except (OSError, pl.exceptions.PolarsError) as exc:
        logger.warning("low_position: 读取 trailing enriched 失败: %s", exc)
        return pl.DataFrame(), None
    if df.is_empty():
        return pl.DataFrame(), None
    for c in ("raw_close", "amount", "turnover_rate", "change_pct", "consecutive_limit_ups"):
        if c not in df.columns:
            dtype = pl.Int64 if c == "consecutive_limit_ups" else pl.Float64
            df = df.with_columns(pl.lit(None, dtype=dtype).alias(c))
    df = (
        df.with_columns(pl.col("symbol").str.to_uppercase().alias("symbol"))
        .sort(["symbol", "date"])
        .with_columns([
            pl.col("close").shift(5).over("symbol").alias("_c5"),
            pl.col("close").shift(20).over("symbol").alias("_c20"),
            pl.col("close")
            .rolling_max(_TRAIL_DAYS, min_samples=_MIN_TRAIL_SAMPLES)
            .over("symbol")
            .alias("_hi250"),
        ])
    )
    latest = (
        df.group_by("symbol")
        .agg([
            pl.col("date").last().alias("metrics_date"),
            pl.col("close").last().alias("_close"),
            pl.col("raw_close").last().alias("_raw_close"),
            pl.col("amount").last().alias("amount"),
            pl.col("turnover_rate").last().alias("turnover_rate"),
            pl.col("change_pct").last().alias("change_pct"),
            pl.col("consecutive_limit_ups").last().alias("_boards"),
            pl.col("_c5").last().alias("_c5"),
            pl.col("_c20").last().alias("_c20"),
            pl.col("_hi250").last().alias("_hi250"),
        ])
        .with_columns([
            (pl.col("_close") / pl.col("_c5") - 1.0).cast(pl.Float64).alias("ret5"),
            (pl.col("_close") / pl.col("_c20") - 1.0).cast(pl.Float64).alias("ret20"),
            (pl.col("_close") / pl.col("_hi250") - 1.0).cast(pl.Float64).alias("dd250"),
            pl.col("_close").alias("close"),
            pl.col("_boards").fill_null(0).cast(pl.Int64).alias("boards"),
            pl.coalesce([pl.col("_raw_close"), pl.col("_close")]).alias("price"),
        ])
        .drop(["_close", "_raw_close", "_c5", "_c20", "_hi250", "_boards"])
    )
    metrics_as_of = str(latest["metrics_date"].max()) if not latest.is_empty() else None
    return latest, metrics_as_of


def _instruments(data_dir: Path) -> pl.DataFrame:
    p = data_dir / "instruments" / "instruments.parquet"
    try:
        raw = pl.read_parquet(p)
    except (OSError, pl.exceptions.PolarsError) as exc:
        logger.warning("low_position: 读取 instruments 失败: %s", exc)
        return pl.DataFrame()
    if raw.is_empty() or "symbol" not in raw.columns:
        return pl.DataFrame()
    keep = [c for c in ("symbol", "total_shares", "float_shares") if c in raw.columns]
    df = raw.select(keep).with_columns(pl.col("symbol").str.to_uppercase().alias("symbol"))
    for c in ("total_shares", "float_shares"):
        if c not in df.columns:
            df = df.with_columns(pl.lit(None, dtype=pl.Float64).alias(c))
    return df.unique("symbol")


def _market_indexes(data_dir: Path) -> list[dict]:
    """五个指数的五态（生命周期页同一块 board；缺 board 时逐个回退现场算）。"""
    out: list[dict] = []
    for sym in lifecycle_board.BOARD_SYMBOLS:
        peer = lifecycle_board.board_peer(sym)
        payload = lifecycle_board.lookup(data_dir, sym, peer, STOCK_STATE_THETA)
        if payload is None:
            try:
                payload = market_lifecycle.build(
                    data_dir, symbol=sym, peer=peer, threshold=STOCK_STATE_THETA
                )
            except Exception:
                logger.warning("low_position: 指数 %s 五态回退计算失败", sym, exc_info=True)
                payload = None
        if not payload or not payload.get("available"):
            continue
        st = payload.get("state") or {}
        pos = payload.get("position") or {}
        out.append({
            "symbol": sym,
            "name": payload.get("name") or sym,
            "as_of": payload.get("as_of"),
            "state": st.get("state"),
            "state_label": st.get("state_label"),
            "since": st.get("since"),
            "age_days": st.get("age_days"),
            "stale": bool(st.get("stale")),
            "cycle_no": pos.get("cycle_no"),
        })
    return out


def load_baseline(data_dir: Path) -> dict | None:
    p = data_dir / "low_position" / "baseline.json"
    if not p.is_file():
        return None
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("low_position: 读取 baseline 失败 %s: %s", p, exc)
        return None
    return payload if isinstance(payload, dict) else None


def load_conditional(data_dir: Path) -> dict | None:
    """条件基线 + 预注册检验产物；缺失显示「未验证」，不补零。"""
    p = data_dir / "low_position" / "conditional.json"
    if not p.is_file():
        return None
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("low_position: 读取 conditional 失败 %s: %s", p, exc)
        return None
    return payload if isinstance(payload, dict) else None


def _stamp(data_dir: Path) -> str:
    parts: list[str] = []
    for name in (
        "stock_state_progress.parquet",
        "stock_state_history.parquet",
        "stock_state_events.parquet",
        "stock_state_transitions.parquet",
    ):
        p = data_dir / name
        try:
            st = p.stat()
            parts.append(f"{st.st_mtime_ns}|{st.st_size}")
        except OSError:
            parts.append("-")
    # 最新分区名：只 scandir 目录名，再从头校验 part.parquet；不要把 5000+ 个历史分区
    # 逐个 stat（Docker 绑定挂载上一次就是 5~12s，缓存命中也会被拖慢）。同时戳最近
    # 6 个真实分区文件的 mtime/size：当日分区盘中会被覆写，只靠目录名发现不了；更早的
    # 历史回补由 TTL 兜底。
    latest = "-"
    recent_parts: list[str] = []
    for name in reversed(_enriched_date_names(data_dir)):
        part = data_dir / "kline_daily_enriched" / name / "part.parquet"
        try:
            if not part.is_file():
                continue
            st = part.stat()
        except OSError:
            continue
        if latest == "-":
            latest = name
        recent_parts.append(f"{name}:{st.st_mtime_ns}|{st.st_size}")
        if len(recent_parts) >= _STAMP_RECENT_PARTITIONS:
            break
    parts.append(latest)
    parts.extend(recent_parts)
    try:
        st = (data_dir / "low_position" / "baseline.json").stat()
        parts.append(f"{st.st_mtime_ns}|{st.st_size}")
    except OSError:
        parts.append("-")
    try:
        st = (data_dir / "low_position" / "conditional.json").stat()
        parts.append(f"{st.st_mtime_ns}|{st.st_size}")
    except OSError:
        parts.append("-")
    # 成长低位清单与跟踪记录（scripts/low_position_growth.py 产出）
    for name in ("growth.json", "growth_track.json", "normalized.json", "normalized_track.json"):
        try:
            st = (data_dir / "low_position" / name).stat()
            parts.append(f"{st.st_mtime_ns}|{st.st_size}")
        except OSError:
            parts.append("-")
    # 指数五态走 lifecycle_board 缓存；它更新时也要让本页缓存失效。
    try:
        st = (data_dir / "user_data" / "lifecycle_board.json").stat()
        parts.append(f"{st.st_mtime_ns}|{st.st_size}")
    except OSError:
        parts.append("-")
    # 质量/估值体检读财务、股本、行业与历史 ST；名称/市值读维表与同花顺简称。
    for rel in (
        "financials/income/part.parquet",
        "financials/balance_sheet/part.parquet",
        "financials/cash_flow/part.parquet",
        "financials/shares/part.parquet",
        "ext_data/ext_hy_ths/part.parquet",
        "ext_data/ext_gn_ths/part.parquet",
        "instruments/instruments.parquet",
        "_st_hist/st_days.parquet",
    ):
        try:
            st = (data_dir / rel).stat()
            parts.append(f"{st.st_mtime_ns}|{st.st_size}")
        except OSError:
            parts.append("-")
    return "|".join(parts)


def build_low_position(repo) -> dict:
    """页面唯一入口；按输入指纹缓存（进度/事件/基线/最新行情分区变化即失效）。"""
    data_dir = Path(repo.store.data_dir)
    stamp = _stamp(data_dir)
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get(str(data_dir))
        if hit is not None and hit[0] == stamp and now - hit[1] < _CACHE_TTL:
            return hit[2]
    with _BUILD_LOCK:
        # 等锁期间输入可能已经变了；重算 stamp 并再查一次，避免把旧结果写回。
        stamp = _stamp(data_dir)
        now = time.monotonic()
        with _CACHE_LOCK:
            hit = _CACHE.get(str(data_dir))
            if hit is not None and hit[0] == stamp and now - hit[1] < _CACHE_TTL:
                return hit[2]
        payload = _build(data_dir)
        with _CACHE_LOCK:
            _CACHE[str(data_dir)] = (stamp, time.monotonic(), payload)
        return payload


def _annotate_h2(h2: dict | None, as_of: str) -> dict | None:
    """H2 用 20 个自然日窗；波首+20 自然日还没到 = 窗口未满，不能当已完成读数展示。"""
    if not isinstance(h2, dict):
        return h2
    out = dict(h2)
    wave = out.get("wave")
    if wave:
        try:
            end = date.fromisoformat(str(wave)) + timedelta(days=20)
            out["window_end"] = end.isoformat()
            out["complete"] = date.fromisoformat(as_of) >= end
        except ValueError:
            pass
    return out


def _empty_payload(reason: str, as_of: str | None = None) -> dict:
    return {
        "state": "no_data",
        "reason": reason,
        "as_of": as_of,
        "metrics_as_of": None,
        "data": {
            "progress_as_of": as_of, "metrics_as_of": None, "aligned": False,
            "n_progress": 0, "n_st_excluded": 0,
        },
        "summary": {
            "n_progress": 0, "n_candidates": 0, "st_excluded": 0,
            "stage_counts": {s: 0 for s in STAGES},
        },
        "stage_meta": [STAGE_META[s] for s in STAGES],
        "market": {"indexes": [], "stock_state": None},
        "candidates": [],
        "industries": [],
        "baseline": None,
        "conditional": None,
        "growth": low_position_growth.empty_growth("无五态进度，成长低位清单不可用", as_of),
        "normalized": low_position_normalized.empty_normalized("无五态进度，周期正常化清单不可用", as_of),
        "value_screen": {
            "available": False, "as_of": as_of, "quality_cut": None, "value_cut": None,
            "counts": None, "definitions": low_position_value.DEFINITIONS,
            "caveat": "当前无候选，体检列不可用；不参与默认候选与排序。",
        },
        "caveats": [reason],
    }


def _build(data_dir: Path) -> dict:
    prog_path = data_dir / "stock_state_progress.parquet"
    try:
        prog = pl.read_parquet(prog_path)
    except (OSError, pl.exceptions.PolarsError) as exc:
        logger.warning("low_position: 读取 progress 失败: %s", exc)
        return _empty_payload(
            f"stock_state_progress.parquet 缺失或不可读（{prog_path.name}）；先等 18:30 的个股五态重放跑完。"
        )
    if prog.is_empty() or "state" not in prog.columns:
        return _empty_payload("stock_state_progress.parquet 为空或字段不完整。")
    as_of = str(prog["as_of"][0]) if "as_of" in prog.columns and prog.height else None
    if not as_of:
        return _empty_payload("stock_state_progress.parquet 没有 as_of，无法确定数据日。")

    # 只留五态机的低位两态；再按分段取三段候选。
    if not {"state", "symbol"}.issubset(prog.columns):
        return _empty_payload("stock_state_progress.parquet 缺少 state/symbol 字段。")
    for c in ("gap_pp", "since", "close", "chg_1d", "chg_since", "chg_high", "chg_low", "name", "ind"):
        if c not in prog.columns:
            prog = prog.with_columns(pl.lit(None).alias(c))
    n_progress_all = int(prog.height)
    prog_all = prog
    prog = prog.with_columns(pl.col("symbol").cast(pl.Utf8).str.to_uppercase().alias("symbol"))
    prog = prog.filter(pl.col("state").is_in(["downtrend", "bottom_forming"]))
    st_mask = [_is_st(v) for v in prog["name"].to_list()]
    st_excluded = int(sum(st_mask))
    prog = prog.filter(pl.Series("_keep", [not x for x in st_mask]))
    stage_rows: list[dict] = []
    for r in prog.iter_rows(named=True):
        stage = _stage_of(str(r["state"]), _num(r.get("gap_pp")))
        if stage is None:
            continue
        stage_rows.append({**r, "_stage": stage})
    if not stage_rows:
        return _empty_payload("当前没有处于「下行 / 底部形成」的候选。", as_of)

    symbols = [str(r["symbol"]) for r in stage_rows]
    metrics, metrics_as_of = trailing_metrics(data_dir, as_of, symbols)
    inst = _instruments(data_dir)
    if not metrics.is_empty() and not inst.is_empty():
        metrics = metrics.join(inst, on="symbol", how="left")
    elif not metrics.is_empty():
        metrics = metrics.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("total_shares"),
            pl.lit(None, dtype=pl.Float64).alias("float_shares"),
        )
    metrics_map = {str(r["symbol"]): r for r in metrics.iter_rows(named=True)} if not metrics.is_empty() else {}
    state_dates = _state_dates(data_dir)
    as_of_idx = bisect.bisect_left(state_dates, as_of) if state_dates else 0

    candidates: list[dict] = []
    for r in stage_rows:
        sym = str(r["symbol"])
        m = metrics_map.get(sym, {})
        gap = _num(r.get("gap_pp"))
        since = str(r.get("since")) if r.get("since") is not None else None
        age_days = None
        if since and state_dates:
            si = bisect.bisect_left(state_dates, since)
            age_days = max(0, as_of_idx - si) if si < len(state_dates) else None
        # 用 gap 反推前低/触发：bottom_forming: bounce = θ - gap；downtrend: bounce = band - gap。
        theta_or_band = STOCK_STATE_THETA if r["state"] == "bottom_forming" else STOCK_STATE_BAND
        bounce = (theta_or_band - gap / 100.0) if gap is not None else None
        # 状态机只在「跌破前低」时退出底部形成，所以反弹可以回落到 0% 附近；
        # 负 bounce 只可能是数据异常，不反推一个正的前低参考。
        to_low_pct = (-bounce / (1.0 + bounce)) if (bounce is not None and bounce >= 0) else None
        next_label = STAGE_META.get(str(r["_stage"]), {}).get("next_label")
        raw_close = _num(m.get("price"))
        total_shares = _num(m.get("total_shares"))
        dd250 = _num(m.get("dd250"))
        chg = _num(m.get("change_pct"))
        boards = int(m.get("boards") or 0)
        candidates.append({
            "symbol": sym,
            "name": r.get("name") or "",
            "industry": r.get("ind") or "未分类",
            "board": _board(sym),
            "state": r["state"],
            "state_label": {"downtrend": "下行", "bottom_forming": "底部形成"}.get(
                r["state"], r["state"]
            ),
            "stage": r["_stage"],
            "gap_pp": round(gap, 2) if gap is not None else None,
            # gap_pp 是「反弹幅度还差几个百分点」；换成价格「再涨百分之几」需要按当前反弹幅度换算：
            #   bounce = θ/band − gap/100，再涨 = (1+θ/band)/(1+bounce) − 1。
            # 不能直接写 gap/100（那会把 8.83% 写成 10.14%）。gap < 0 表示已越过确认线 → 0。
            "trigger_pct": _trigger_pct(gap, theta_or_band, bounce),
            "next_label": next_label,
            "to_low_pct": round(to_low_pct, 4) if to_low_pct is not None else None,
            "since": since,
            "age_days": age_days,
            "chg_since": _num(r.get("chg_since")),
            "dd250": round(dd250, 4) if dd250 is not None else None,
            "dd_bucket": _dd_bucket(dd250),
            "ret5": _num(m.get("ret5")),
            "ret20": _num(m.get("ret20")),
            "price": raw_close,
            "change_pct": chg,
            "amount": _num(m.get("amount")),
            "turnover_rate": _num(m.get("turnover_rate")),
            "boards": boards,
            "limit_up": boards >= 1,
            "market_cap": (raw_close * total_shares) if (raw_close and total_shares) else None,
        })

    stage_counts = {s: sum(1 for c in candidates if c["stage"] == s) for s in STAGES}
    industries: dict[str, dict] = {}
    for c in candidates:
        ind = c["industry"]
        g = industries.setdefault(ind, {
            "industry": ind, "total": 0, "stage_counts": {s: 0 for s in STAGES},
            "_gaps": [], "_dd": [], "_ret20": [], "_amount": [],
        })
        g["total"] += 1
        g["stage_counts"][c["stage"]] += 1
        if c["gap_pp"] is not None:
            g["_gaps"].append(c["gap_pp"])
        if c["dd250"] is not None:
            g["_dd"].append(c["dd250"])
        if c["ret20"] is not None:
            g["_ret20"].append(c["ret20"])
        if c["amount"] is not None:
            g["_amount"].append(c["amount"])

    def _med(vals: list[float]) -> float | None:
        if not vals:
            return None
        s = sorted(vals)
        n = len(s)
        return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2

    industries_out = []
    for g in industries.values():
        industries_out.append({
            "industry": g["industry"],
            "total": g["total"],
            "stage_counts": g["stage_counts"],
            "med_gap_pp": round(_med(g["_gaps"]), 2) if g["_gaps"] else None,
            "med_dd250": round(_med(g["_dd"]), 4) if g["_dd"] else None,
            "med_ret20": round(_med(g["_ret20"]), 4) if g["_ret20"] else None,
            "med_amount": _med(g["_amount"]),
        })
    industries_out.sort(key=lambda x: (-x["total"], x["industry"]))
    candidates.sort(key=lambda c: (
        c["gap_pp"] if c["gap_pp"] is not None else 1e9,
        -(c["dd250"] or 0.0),
        c["symbol"],
    ))

    try:
        value_fields, value_screen = low_position_value.candidate_values(
            data_dir, prog_all, [c["symbol"] for c in candidates]
        )
    except Exception:
        logger.warning("low_position: 质量/估值体检失败，候选字段留空", exc_info=True)
        value_fields, value_screen = {}, {
            "available": False, "as_of": as_of, "quality_cut": None, "value_cut": None,
            "counts": None, "definitions": low_position_value.DEFINITIONS,
            "caveat": "质量/估值体检计算失败，候选字段留空；不参与默认候选与排序。",
        }
    if value_screen.get("available"):
        for c in candidates:
            c["value"] = value_fields.get(c["symbol"])
    else:
        for c in candidates:
            c["value"] = None

    snapshot_full = stock_state.snapshot(data_dir)
    snapshot = snapshot_full
    if snapshot is not None:
        snapshot = {
            "as_of": snapshot.get("as_of"),
            "n": snapshot.get("n"),
            "shares": snapshot.get("shares"),
            "ladder": snapshot.get("ladder"),
            "prog_asof": snapshot.get("prog_asof"),
            "event": snapshot.get("event"),
            "events": snapshot.get("events"),
            "event_h2": _annotate_h2(snapshot.get("event_h2"), as_of),
        }
    market = {
        "indexes": _market_indexes(data_dir),
        "stock_state": snapshot,
    }
    aligned = bool(metrics_as_of and metrics_as_of == as_of)
    caveats = [
        f"五态机按复权价与固定 θ={STOCK_STATE_THETA:.0%}、band={STOCK_STATE_BAND:.0%} 运行（与 /lifecycle 个股明细同源）；阈值改变会改变分段。",
        "状态进度是盘后重放产出（as_of=" + as_of + "）；盘中不更新。",
        "ST / 退市整理已剔除；候选不构成买入清单，gap_pp 是状态出口距离，不是收益预测。",
        "底部形成态只有跌破前低才退回下行：进入后可以回落甚至接近前低而不退出，bf_early 含这类失败反弹。",
        "「行业核心 / 好公司 / 好价格」是当前截面的描述性体检列，不参与默认候选与排序；2023-10→2026-12 与 2015-2023.09 两轮预注册检验均未通过，不是买卖判定。",
    ]
    if snapshot_full is not None and snapshot_full.get("as_of") not in (None, as_of):
        caveats.append(
            f"个股五态快照日（{snapshot_full.get('as_of')}）与进度日（{as_of}）不一致：分布/事件按快照日，候选按进度日。"
        )
    h2_now = snapshot.get("event_h2") if snapshot is not None else None
    if isinstance(h2_now, dict) and h2_now.get("complete") is False:
        caveats.append(
            f"页头 H2 取自波首 {h2_now.get('wave')}，20 个自然日窗到 {h2_now.get('window_end')} 才满；当前读数窗口未满，条件基线只使用已完成窗。"
        )
    if not aligned:
        caveats.append(
            f"指标日（{metrics_as_of or '—'}）与五态进度日（{as_of}）不一致：行情分区还没跟上或缺失，估值/收益类读数请勿跨日使用。"
        )
    return {
        "state": "ok",
        "reason": None,
        "as_of": as_of,
        "metrics_as_of": metrics_as_of,
        "data": {
            "progress_as_of": as_of,
            "metrics_as_of": metrics_as_of,
            "aligned": aligned,
            "n_progress": n_progress_all,
            "n_st_excluded": st_excluded,
        },
        "summary": {
            "n_progress": n_progress_all,
            "n_candidates": len(candidates),
            "st_excluded": st_excluded,
            "stage_counts": stage_counts,
        },
        "stage_meta": [STAGE_META[s] for s in STAGES],
        "market": market,
        "candidates": candidates,
        "industries": industries_out,
        "baseline": load_baseline(data_dir),
        "conditional": load_conditional(data_dir),
        "growth": low_position_growth.load_growth(data_dir, as_of),
        "normalized": low_position_normalized.load_normalized(data_dir, as_of),
        "value_screen": value_screen,
        "caveats": caveats,
    }
