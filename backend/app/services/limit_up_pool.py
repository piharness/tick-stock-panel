"""同花顺涨停池 —— 全量涨停原因（覆盖所有涨停，不只龙虎榜）。

为什么要有这一层：龙虎榜的 `limit_reason` 只覆盖上榜股（12-03：79/91），
而页面要回答「今天每条题材里有谁」，缺 60% 的原因就只能把一半涨停划进「未归因」。
同花顺涨停池对**每只涨停**都给 `reason_type`，并且附带首封时间、开板次数、
板型（一字/T字/换手）、封单额 —— 这些正是「怎么搭台唱戏」要看的东西。

数据边界（实测 2026-12-04）：
- 接口只接受**近一年**的日期（2025-11-28 可取，2025-11-03 报「date参数不合法」）；
  和龙虎榜 provider 一样，窗口外永久不可补 —— 所以每天都要落盘。
- 一页 200 条，涨停 400+ 的日子要翻页；本模块自己翻。
- 页面路径**只读本地 parquet**，不现拉：接口在盘后才有当天数据，盘中现拉是空。

存储：`data/limit_up_pool/date=YYYY-MM-DD.parquet`（每日一个文件，约 90 行）。
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.request
from datetime import date as date_cls
from datetime import datetime, timedelta, timezone
from pathlib import Path

import polars as pl

from app.services.dragon_tiger import derive_thscode

logger = logging.getLogger(__name__)

POOL_DIR = "limit_up_pool"

_URL = (
    "https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool"
    "?page={page}&limit=200"
    "&field=199112,10,9001,330323,330324,330325,9002,330329,133971,133970,1968584,3475914,9003,9004"
    "&filter=HS,GEM2STAR&order_field=330324&order_type=0&date={date}"
)
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "https://data.10jqka.com.cn/",
}
_CN_TZ = timezone(timedelta(hours=8))

#: 落盘 schema。字段名与 enriched 对齐（change_pct 为小数、turnover_rate 为百分数），
#: 避免下游再把 10.08% 当成 0.1008 用错一次。
COLUMNS: dict[str, pl.DataType] = {
    "symbol": pl.Utf8,
    "name": pl.Utf8,
    "reason": pl.Utf8,
    "first_seal": pl.Utf8,
    "last_seal": pl.Utf8,
    "opens": pl.Int32,
    "high_days": pl.Utf8,
    "boards": pl.Int32,
    "limit_type": pl.Utf8,
    "seal_amount": pl.Float64,
    "turnover_rate": pl.Float64,
    "float_mcap": pl.Float64,
    "change_pct": pl.Float64,
    "suc_rate": pl.Float64,
}

_BOARD_RE = re.compile(r"(\d+)\s*天\s*(\d+)\s*板")
_LIAN_RE = re.compile(r"(\d+)\s*连板")


class PoolError(RuntimeError):
    """接口错误。`date_invalid=True` 表示该日期在一年窗口之外（不可补）。"""

    def __init__(self, message: str, *, date_invalid: bool = False):
        super().__init__(message)
        self.date_invalid = date_invalid


def _fmt_time(ts: object) -> str | None:
    """接口给的是 epoch 秒（UTC），转成上海时区的 HH:MM。"""
    try:
        value = int(float(ts))
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return datetime.fromtimestamp(value, tz=_CN_TZ).strftime("%H:%M")


def boards_of(high_days: str | None) -> int:
    """`6天6板` → 6，`2连板` → 2，`首板` → 1。解析失败按 1。"""
    text = str(high_days or "")
    m = _BOARD_RE.search(text)
    if m:
        return int(m.group(2))
    m = _LIAN_RE.search(text)
    if m:
        return int(m.group(1))
    return 1


def normalize_row(raw: dict) -> dict | None:
    """接口单行 → 落盘行。代码不可识别时丢弃（与龙虎榜同一套规则）。"""
    symbol = derive_thscode(raw.get("code"))
    if symbol is None:
        return None
    try:
        change_pct = float(raw.get("change_rate")) / 100.0 if raw.get("change_rate") is not None else None
    except (TypeError, ValueError):
        change_pct = None
    opens = raw.get("open_num")
    return {
        "symbol": symbol,
        "name": raw.get("name"),
        "reason": (str(raw.get("reason_type")).strip() or None) if raw.get("reason_type") else None,
        "first_seal": _fmt_time(raw.get("first_limit_up_time")),
        "last_seal": _fmt_time(raw.get("last_limit_up_time")),
        "opens": int(opens) if opens is not None else 0,
        "high_days": raw.get("high_days"),
        "boards": boards_of(raw.get("high_days")),
        "limit_type": raw.get("limit_up_type"),
        "seal_amount": float(raw["order_amount"]) if raw.get("order_amount") is not None else None,
        "turnover_rate": float(raw["turnover_rate"]) if raw.get("turnover_rate") is not None else None,
        "float_mcap": float(raw["currency_value"]) if raw.get("currency_value") is not None else None,
        "change_pct": change_pct,
        "suc_rate": float(raw["limit_up_suc_rate"]) if raw.get("limit_up_suc_rate") is not None else None,
    }


def _get(page: int, iso: str, *, timeout: float = 20.0) -> dict:
    url = _URL.format(page=page, date=iso)
    req = urllib.request.Request(url, headers=_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        raise PoolError(f"请求失败 {iso} p{page}: {e}") from e
    if payload.get("status_code") != 0:
        msg = str(payload.get("status_msg") or "unknown")
        raise PoolError(
            f"接口错误 {iso}: {msg}",
            date_invalid=("date参数不合法" in msg or ("date" in msg and "合法" in msg)),
        )
    return payload


def fetch_day(trade_date: date_cls, *, sleep_s: float = 0.8) -> list[dict]:
    """抓一天的全量涨停（自动翻页），返回规范化的行。仅回填脚本/定时任务调用。"""
    iso = trade_date.strftime("%Y%m%d")
    rows: list[dict] = []
    page = 1
    while True:
        payload = _get(page, iso)
        data = payload.get("data") or {}
        info = data.get("info") or []
        total = int((data.get("page") or {}).get("total") or 0)
        for raw in info:
            row = normalize_row(raw)
            if row is not None:
                rows.append(row)
        if not info or len(rows) >= total:
            break
        page += 1
        time.sleep(sleep_s)
    return rows


def day_path(data_dir: Path, trade_date: date_cls) -> Path:
    return Path(data_dir) / POOL_DIR / f"date={trade_date.isoformat()}.parquet"


def has_day(data_dir: Path, trade_date: date_cls) -> bool:
    return day_path(data_dir, trade_date).exists()


def write_day(data_dir: Path, trade_date: date_cls, rows: list[dict]) -> Path:
    """原子写。空表也写（记住「这天已经拉过且没有涨停」）。"""
    path = day_path(data_dir, trade_date)
    path.parent.mkdir(parents=True, exist_ok=True)
    df = pl.DataFrame(rows, schema=COLUMNS) if rows else pl.DataFrame(schema=COLUMNS)
    tmp = path.with_name(path.name + ".part")
    df.write_parquet(tmp)
    tmp.replace(path)
    return path


def load_day(data_dir: Path, trade_date: date_cls) -> dict[str, dict]:
    """页面路径：读本地一天，返回 symbol → 行。缺文件返回空字典（不现拉）。"""
    path = day_path(data_dir, trade_date)
    if not path.exists():
        return {}
    try:
        df = pl.read_parquet(path)
    except Exception as e:  # noqa: BLE001
        logger.warning("涨停池读取失败 %s: %s", trade_date, e)
        return {}
    return {r["symbol"]: r for r in df.rows(named=True)}


def days_available(data_dir: Path) -> list[date_cls]:
    base = Path(data_dir) / POOL_DIR
    if not base.is_dir():
        return []
    out: list[date_cls] = []
    for path in base.glob("date=*.parquet"):
        try:
            out.append(date_cls.fromisoformat(path.stem[5:]))
        except ValueError:
            continue
    return sorted(out)
