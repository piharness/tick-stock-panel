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
import statistics
import time
import urllib.request
from datetime import date as date_cls
from datetime import datetime, timedelta, timezone
from pathlib import Path

import polars as pl

from app.services.dragon_tiger import derive_thscode

logger = logging.getLogger(__name__)

POOL_DIR = "limit_up_pool"

#: 盘后验收口径。固定下限只负责识别空快照；真实冰点日由中位数偏离承担软异常，
#: 不能再拍一个「至少几十只」的门槛。原因覆盖率 90% 是硬门槛；偏离 [0.5×, 2×]
#: 只判可疑并继续重试，不把真实但极端的交易日说成无效数据。
VERIFY_MIN_ROWS = 1
VERIFY_MIN_REASON_RATE = 0.90
VERIFY_BASELINE_DAYS = 20
VERIFY_MIN_ROW_RATIO = 0.5
VERIFY_MAX_ROW_RATIO = 2.0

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
#:
#: `source` 区分同花顺直连（ths）与 Tushare 转发（tushare）。两者本是同一份榜单，
#: 但 Tushare 的字段名/时间格式/单位都经过一次转换，回看时要知道这一行从哪来。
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
    "source": pl.Utf8,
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
        "source": "ths",
    }


#: Tushare 的时间字段可能是 `09:25:00`、`092500`、`92500`、`09:25` 四种写法
#: （文档没给样例，实测取决于接口版本）。四种都要认，认不出返回 None —— 宁可
#: 显示「—」也不要猜一个 00:00，否则「首封中位」会被午夜污染。
def _parse_clock(value: object) -> str | None:
    """`092500` / `92500` / `09:25:00` / `09:25` → `09:25`。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in {"0", "None", "nan"}:
        return None
    if ":" in text:
        parts = text.split(":")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            hour, minute = int(parts[0]), int(parts[1])
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                return f"{hour:02d}:{minute:02d}"
        return None
    digits = text.zfill(6)
    if len(digits) != 6 or not digits.isdigit():
        return None
    hour, minute = int(digits[:2]), int(digits[2:4])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


def _norm_tushare_symbol(value: object) -> str | None:
    """Tushare 给的是 `000158.SZ`，已经是我们要的形态；只做形态校验。"""
    text = str(value or "").strip().upper()
    if len(text) != 9 or text[6] != ".":
        return None
    head, tail = text[:6], text[7:]
    if not head.isdigit() or tail not in {"SH", "SZ", "BJ"}:
        return None
    return text


def normalize_tushare_row(raw: dict) -> dict | None:
    """Tushare `limit_list_ths` 单行 → 与同花顺直连**同一套 schema**。

    字段对照（左 Tushare，右 本地）：
        lu_desc → reason        open_num → opens         tag → high_days
        status  → limit_type    limit_amount → seal_amount
        first_lu_time → first_seal    last_lu_time → last_seal
        turnover_rate → turnover_rate（都是百分数）
        free_float → float_mcap       pct_chg → change_pct（百分数 → 小数）
        limit_up_suc_rate → suc_rate

    `seal_amount` 按文档的「封单额(元)」原样存。若某天接口改为给「封单量(手）」，
    量级会差两个数量级 —— 届时用 `--check` 的封单中位数能立刻看出来，这里不猜。
    """
    symbol = _norm_tushare_symbol(raw.get("ts_code"))
    if symbol is None:
        return None
    try:
        change_pct = float(raw["pct_chg"]) / 100.0 if raw.get("pct_chg") is not None else None
    except (TypeError, ValueError):
        change_pct = None
    opens = raw.get("open_num")

    def _f(key: str) -> float | None:
        value = raw.get(key)
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    status = (str(raw.get("status")).strip() or None) if raw.get("status") else None
    tag = (str(raw.get("tag")).strip() or None) if raw.get("tag") else None
    boards = boards_of(tag)
    if boards == 1 and status:
        boards = boards_of(status)  # tag 缺失时退到 status 的「N连板」
    return {
        "symbol": symbol,
        "name": raw.get("name"),
        "reason": (str(raw.get("lu_desc")).strip() or None) if raw.get("lu_desc") else None,
        "first_seal": _parse_clock(raw.get("first_lu_time")),
        "last_seal": _parse_clock(raw.get("last_lu_time")),
        "opens": int(opens) if opens is not None else 0,
        "high_days": tag,
        "boards": boards,
        # 板型：status 是「一字板/T字板/换手板」；意外值原样保留，方便体检时发现
        "limit_type": status,
        "seal_amount": _f("limit_amount"),
        "turnover_rate": _f("turnover_rate"),
        "float_mcap": _f("free_float"),
        "change_pct": change_pct,
        "suc_rate": _f("limit_up_suc_rate"),
        "source": "tushare",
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


#: Tushare `limit_list_ths` 的 limit_type 取值。只取涨停池：连板池是它的子集，
#: 合并进来会重复计数。
TUSHARE_LIMIT_TYPE = "涨停池"
TUSHARE_FIELDS = ",".join([
    "ts_code", "trade_date", "name", "lu_desc", "open_num", "tag", "status",
    "first_lu_time", "last_lu_time", "limit_amount", "turnover_rate",
    "free_float", "pct_chg", "limit_up_suc_rate",
])


def fetch_day_tushare(trade_date: date_cls, *, token: str) -> list[dict]:
    """抓一天（Tushare 转发版）。非交易日返回空列表，不是错误。

    单次上限 4000 条 —— 涨停最多 500 只左右，撞不到；真撞到说明接口语义变了，
    记一条 warning 而不是静默截断。
    """
    from app.services import tushare_client

    fields, items = tushare_client.call(
        "limit_list_ths",
        {"trade_date": trade_date.strftime("%Y%m%d"), "limit_type": TUSHARE_LIMIT_TYPE},
        token=token,
        fields=TUSHARE_FIELDS,
    )
    if len(items) >= 4000:
        logger.warning("Tushare %s 返回 %s 行，触到单次上限，可能被截断", trade_date, len(items))
    out: list[dict] = []
    for raw in tushare_client.rows_as_dicts(fields, items):
        row = normalize_tushare_row(raw)
        if row is not None:
            out.append(row)
    return out


def day_path(data_dir: Path, trade_date: date_cls) -> Path:
    return Path(data_dir) / POOL_DIR / f"date={trade_date.isoformat()}.parquet"


def has_day(data_dir: Path, trade_date: date_cls) -> bool:
    return day_path(data_dir, trade_date).exists()


def write_day(
    data_dir: Path, trade_date: date_cls, rows: list[dict], *, source: str | None = None,
) -> Path:
    """原子写。空表也写（记住「这天已经拉过且没有涨停」）。

    `source` 只给**没有自带 source 的行**兜底：`normalize_row` 写 `ths`、
    `normalize_tushare_row` 写 `tushare`，调用方不需要重复声明。
    """
    path = day_path(data_dir, trade_date)
    path.parent.mkdir(parents=True, exist_ok=True)
    filled = [{**row, "source": row.get("source") or source or "ths"} for row in rows]
    df = pl.DataFrame(filled, schema=COLUMNS) if filled else pl.DataFrame(schema=COLUMNS)
    tmp = path.with_name(path.name + ".part")
    df.write_parquet(tmp)
    tmp.replace(path)
    return path


def should_replace(
    existing_rows: int,
    new_rows: int,
    *,
    existing_reasons: int | None = None,
    new_reasons: int | None = None,
) -> bool:
    """新快照是否应覆盖：行数绝不减少，同 row 数允许有效原因增加。

    同花顺在盘后增量发布，「文件存在就跳过」会冻住残缺快照，「无脑覆盖」又会让
    网络半页冲掉完整数据，所以以行数单调收敛为主。原因也可能后于名单补齐；若只认
    row 数，覆盖率验收发现不足后，后续同 row 数但原因更全的快照会永远写不进去。

    不传原因计数时保持原契约：同 row 数不重写。
    """
    if new_rows <= 0 or new_rows < existing_rows:
        return False
    if new_rows > existing_rows:
        return True
    return (
        existing_reasons is not None
        and new_reasons is not None
        and new_reasons > existing_reasons
    )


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


def quality_report(data_dir: Path, trade_date: date_cls) -> dict:
    """读当日 parquet 本身，给出 reconciler 可直接消费的验收报告。

    `ok` 只看硬门槛（非空、原因覆盖率 >=90%）；`suspicious` 是相对此前最多 20 个
    已落盘交易日的行数中位数超出 [0.5×, 2×]。`ready = ok and not suspicious`：
    可疑快照仍保留给页面使用，但 reconciler 会继续按退避曲线重拉。历史文件损坏只
    让该基线样本缺席；当日文件损坏则显式抛错，绝不能被当成「没有涨停」。
    """
    path = day_path(data_dir, trade_date)
    if not path.exists():
        return {
            "date": trade_date.isoformat(), "exists": False, "rows": 0,
            "reason_rows": 0, "reason_rate": 0.0, "ok": False,
            "median_rows": None, "median_samples": 0, "row_ratio": None,
            "suspicious": False, "ready": False, "issues": ["当日文件缺失"],
        }

    df = pl.read_parquet(path)
    rows = df.height
    reason_rows = (
        sum(1 for value in df["reason"].to_list() if value is not None and str(value).strip())
        if "reason" in df.columns else 0
    )
    reason_rate = reason_rows / rows if rows else 0.0

    previous_days = [d for d in days_available(data_dir) if d < trade_date]
    previous_days = previous_days[-VERIFY_BASELINE_DAYS:]
    baseline: list[int] = []
    for previous in previous_days:
        try:
            baseline.append(pl.read_parquet(day_path(data_dir, previous), columns=["symbol"]).height)
        except Exception as e:  # noqa: BLE001 — 软基线缺一样本不应否决当日有效产出
            logger.warning("涨停池基线读取失败 %s: %s", previous, e)
    median_rows = float(statistics.median(baseline)) if baseline else None
    row_ratio = rows / median_rows if median_rows and median_rows > 0 else None
    suspicious = row_ratio is not None and not (
        VERIFY_MIN_ROW_RATIO <= row_ratio <= VERIFY_MAX_ROW_RATIO
    )

    issues: list[str] = []
    if rows < VERIFY_MIN_ROWS:
        issues.append(f"行数 {rows} < {VERIFY_MIN_ROWS}")
    if rows and reason_rate < VERIFY_MIN_REASON_RATE:
        issues.append(f"原因覆盖率 {reason_rate:.1%} < {VERIFY_MIN_REASON_RATE:.0%}")
    ok = not issues
    if suspicious:
        issues.append(
            f"行数/近{len(baseline)}日中位数={row_ratio:.2f}，"
            f"超出 [{VERIFY_MIN_ROW_RATIO}, {VERIFY_MAX_ROW_RATIO}]"
        )
    return {
        "date": trade_date.isoformat(), "exists": True, "rows": rows,
        "reason_rows": reason_rows, "reason_rate": reason_rate, "ok": ok,
        "median_rows": median_rows, "median_samples": len(baseline),
        "row_ratio": row_ratio, "suspicious": suspicious,
        "ready": ok and not suspicious, "issues": issues,
    }


def audit(data_dir: Path) -> dict:
    """体检：覆盖范围、缺日、按源计数、首封缺失率、封单量级。

    `seal_median` 是**单位哨兵**：同花顺给「元」，若某天 Tushare 改成给「手」，
    中位数会一次掉两个数量级 —— 比逐行核对更早发现。
    """
    days = days_available(data_dir)
    if not days:
        return {"days": 0}

    rows = reasons = 0
    empty: list[date_cls] = []
    by_source: dict[str, int] = {}
    no_seal = 0
    seal_values: list[float] = []
    for day in days:
        try:
            df = pl.read_parquet(day_path(data_dir, day))
        except Exception as e:  # noqa: BLE001
            logger.warning("体检读取失败 %s: %s", day, e)
            continue
        n = df.height
        rows += n
        if n == 0:
            empty.append(day)
            continue
        reasons += int(df.filter(pl.col("reason").is_not_null()).height)
        if "source" in df.columns:
            for key, count in df.group_by("source").len().rows():
                by_source[str(key)] = by_source.get(str(key), 0) + int(count)
        else:
            # 加 source 列之前落的盘：全部来自同花顺直连，标 legacy 而不假装是新数据
            by_source["ths(legacy)"] = by_source.get("ths(legacy)", 0) + n
        if "seal_amount" in df.columns:
            no_seal += int(df.filter(pl.col("seal_amount").is_null()).height)
            seal_values.extend(
                v for v in df["seal_amount"].to_list() if v is not None and v > 0
            )

    try:
        from app.services.trading_days import kline_trading_days

        cal = [d for d in kline_trading_days(Path(data_dir)) if days[0] <= d <= days[-1]]
    except Exception:  # noqa: BLE001
        cal = []
    missing = sorted(set(cal) - set(days))
    seal_values.sort()
    return {
        "days": len(days),
        "first": days[0].isoformat(),
        "last": days[-1].isoformat(),
        "rows": rows,
        "reasons": reasons,
        "reason_rate": reasons / max(rows, 1),
        "empty_days": len(empty),
        "calendar_days": len(cal),
        "missing": [d.isoformat() for d in missing],
        "by_source": by_source,
        "no_seal": no_seal,
        "seal_median": seal_values[len(seal_values) // 2] if seal_values else None,
    }
