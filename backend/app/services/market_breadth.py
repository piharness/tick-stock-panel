"""宽度快照 —— 同一时刻的个股，不是指数。

为什么要有它：上证是市值加权，几只大票就能把「市场」拉成另一个样子。
2026-12-11 实测：上证 −14.5%（顶部形成），而按个股自己的 250 日高点评，
中位股 **−43.7%**、跌超 25% 的占 **87%**、茅台当天就在一年新高。
一个数字不可能同时回答「指数」和「我的持仓」。

口径:
  - 每只股票**自己的** 250 个交易日高点；用 `change_pct` 累乘，不用 `close`：
    enriched 的前复权基准逐分区漂移，跨月 close 比值不可比。
  - 只保留窗口内 >= 120 行的股票（上市不足半年的不进分母，它们的高点还没形成）。
  - 截面中位 + 三档占比。**这是每天算一次的统计量，不连乘**，所以没有
    「等权指数 21 年 42 倍」的偏置（见 analysis/_market_breadth_rulers.py）。
  - 结果按 `kline_daily_enriched` 的最新分区缓存到 data/user_data/，一天只算一次
    （约 1.2s）；盘后写完新分区才重算。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import date, timedelta
from pathlib import Path

import duckdb
import numpy as np

WINDOW_DAYS = 250
MIN_ROWS = 120
WINDOW_CAL_DAYS = 520          # 250 个交易日 + 长假缓冲
MIN_UNIVERSE = 2000            # 少于此数视为分区没写完，不缓存

_LOCK = threading.Lock()
_MEMO: dict[str, dict] = {}


def latest_partition(data_dir: Path) -> str | None:
    """最新 `date=YYYY-MM-DD` 分区。**不要用 `glob` + `Path.is_dir()`**。

    `glob` 返回的 `Path` 没有 d_type 缓存，`is_dir()` 每条都要一次 `stat`。容器里
    `/app/data` 是 Windows bind mount，一次 stat ≈ 1ms，5300 个分区就是 **5.1 秒** ——
    而它是 `snapshot()` 的第一个调用，每次请求都要走一遍，于是每次请求都付一次。
    `os.scandir` 的 `is_dir()` 读的是 readdir 自带的类型，实测 13ms。
    """
    root = Path(data_dir) / "kline_daily_enriched"
    try:
        names = [e.name for e in os.scandir(root) if e.name.startswith("date=") and e.is_dir()]
    except OSError:
        return None
    return max(names).split("=", 1)[1] if names else None


def _board(symbol: str) -> str:
    code, _, suffix = symbol.partition(".")
    if suffix.upper() == "BJ":
        return "北交所"
    if code.startswith(("300", "301")):
        return "创业板"
    if code.startswith(("688", "689")):
        return "科创"
    return "主板"


def _summary(dds: list[float]) -> dict:
    arr = np.asarray(dds, dtype=float)
    return {
        "n": int(arr.size),
        "median_dd": round(float(np.median(arr)), 4),
        "share_above_10": round(float((arr > -0.10).mean()), 4),
        "share_mid": round(float(((arr > -0.25) & (arr <= -0.10)).mean()), 4),
        "share_below_25": round(float((arr <= -0.25).mean()), 4),
    }


def _rows(data_dir: Path, as_of: str) -> list[tuple[str, float]]:
    cutoff = (date.fromisoformat(as_of) - timedelta(days=WINDOW_CAL_DAYS)).isoformat()
    glob = str(Path(data_dir) / "kline_daily_enriched" / "*" / "*.parquet")
    sql = f"""
        WITH b AS (
          SELECT symbol, CAST(date AS DATE) d, ln(1.0 + change_pct) lr
          FROM read_parquet('{glob}')
          WHERE CAST(date AS DATE) >= DATE '{cutoff}'
            AND change_pct IS NOT NULL AND change_pct > -1 AND change_pct < 1.5
        ), c AS (
          SELECT symbol, d, sum(lr) OVER (PARTITION BY symbol ORDER BY d) cum FROM b
        ), w AS (
          SELECT symbol, d, cum,
                 max(cum) OVER (PARTITION BY symbol ORDER BY d
                                ROWS BETWEEN {WINDOW_DAYS} PRECEDING AND CURRENT ROW) mx,
                 count(*) OVER (PARTITION BY symbol ORDER BY d
                                ROWS BETWEEN {WINDOW_DAYS} PRECEDING AND CURRENT ROW) n,
                 max(d) OVER (PARTITION BY symbol) last_d
          FROM c
        )
        SELECT symbol, exp(cum - mx) - 1
        FROM w WHERE d = last_d AND n >= {MIN_ROWS}
    """
    con = duckdb.connect()
    try:
        con.execute("SET threads=4")
        return [(str(s), float(dd)) for s, dd in con.execute(sql).fetchall()]
    finally:
        con.close()


def _compute(data_dir: Path, as_of: str) -> dict | None:
    rows = _rows(data_dir, as_of)
    if len(rows) < MIN_UNIVERSE:
        return None
    by_board: dict[str, list[float]] = {}
    for sym, dd in rows:
        by_board.setdefault(_board(sym), []).append(dd)
    out = {"as_of": as_of, "window_days": WINDOW_DAYS, "min_rows": MIN_ROWS, **_summary([r[1] for r in rows])}
    out["boards"] = {k: _summary(v) for k, v in sorted(by_board.items())}
    return out


def _read(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def snapshot(data_dir: Path) -> dict | None:
    """按最新分区缓存。任何失败都返回 None —— 宽度坏了不能拖垮生命周期。"""
    as_of = latest_partition(data_dir)
    if as_of is None:
        return None
    if as_of in _MEMO:
        return _MEMO[as_of]
    path = Path(data_dir) / "user_data" / "breadth_snapshot.json"
    cached = _read(path)
    if cached and cached.get("as_of") == as_of and isinstance(cached.get("data"), dict):
        _MEMO[as_of] = cached["data"]
        return _MEMO[as_of]
    with _LOCK:
        if as_of in _MEMO:
            return _MEMO[as_of]
        try:
            data = _compute(data_dir, as_of)
        except Exception:  # noqa: BLE001 —— 宽度是附加读数，不能成为页面单点
            return None
        if data is None:
            return None
        tmp = path.with_suffix(".json.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps({"as_of": as_of, "data": data}, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            pass
        _MEMO.clear()
        _MEMO[as_of] = data
        return data
