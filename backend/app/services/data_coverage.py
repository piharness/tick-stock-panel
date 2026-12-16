"""本地数据覆盖契约 + 对账（日级 + 行/bar 级）与「不可补缺口」台账。

## 为什么不是看「最新分区到了没有」

2026-12-16 实测的三个假绿都不是「文件不在」：

- `kline_minute/date=2026-12-15` 存在（5,578 行，每股 1 根 15:00，应 240 根）；
- `kline_5min/date=2026-12-03` 存在（5,764 行，每股 1 根，应 48 根）；
- `dragon_tiger_seats/date=2026-01-06.parquet` 存在（1,000 行，接口单侧 520，
  只取了第一页 500+500）。

只看「文件在不在 / 最新是哪天」的检查对它们完全失明。所以本模块把「完整」定义成
一份可对账的契约：

    expected_days(asset) − actual_days(asset) − ledger.unrecoverable = missing
    partial_days(asset)（行/bar 级，按 75% 覆盖率门槛）= partial

- **expected_days**：交易日历 ∩ [available_from, 最新应有交易日]。`available_from`
  是「上游从这天起能提供」的声明，不是取实际最早那天（否则缺的永远被自己藏掉）。
  交易日历以本地 `kline_daily_enriched` 分区为权威（2005 起逐日、离线可得），
  更早的指数/ETF 历史日用 backfill 包里的 000001.SH 补齐（若存在）。
- **partial_days**：日内表用 parquet 元数据行数 ÷ (同日 enriched 行数 × 应有 bar 数)
  判定（< 75% 即部分残缺）。不读数据本体，扫 500+ 分区是秒级。
- **ledger**：源窗口外 / 无历史接口等**物理不可补**的缺口，显式登记在
  `data/maintenance/coverage_ledger.json`（带理由与证据），从 missing 中扣除 ——
  但不会被伪装成「完整」：报告里单独列 `unrecoverable`。

结论只有三种：`ok`（无 missing/partial）、`gap`（有可补缺口）、`unknown`（判不了）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import polars as pl

LEDGER_REL = Path("maintenance") / "coverage_ledger.json"
LEDGER_SCHEMA_VERSION = 1

_DATE_DIR = re.compile(r"date=(\d{4}-\d{2}-\d{2})")
_MONTH_DIR = re.compile(r"date=(\d{4}-\d{2})")
_DATE_FILE = re.compile(r"date=(\d{4}-\d{2}-\d{2})\.(?:json|parquet)$")

#: 行/bar 级部分残缺门槛（按日总行数 / (同日 enriched 行数 × 应有 bar 数)）。
#: 取 0.98：实测完整日的比值全部 ≥0.9998（只有 2024-11-07 的 0.897 与爬坡段、
#: 2026-12-15 的 0.004 低于它）。旧的 0.75 会把 06-30（0.801）、07-01（0.863）、
#: 07-02（0.941）这些缺 6–20% 标的部分日判成完整——漏掉的正是要治的那一类。
PARTIAL_RATIO = 0.98

#: 各表「每股每个交易日应有 bar 数」（仅日内表参与 partial 判定）。
_INTRADAY_BARS = {
    "kline_minute": 240,
    "kline_5min": 48,
    "kline_15min": 16,
    "kline_30min": 8,
    "kline_60min": 4,
}


def ledger_path(data_dir: Path) -> Path:
    return Path(data_dir) / LEDGER_REL


def load_ledger(data_dir: Path) -> dict[str, dict[str, Any]]:
    """读台账；损坏/缺失返回空 dict（调用方不得把空当作「无不可补缺口」之外的结论，
    但台账本身就是人/工具登记的证据，缺失时账上的缺口会照常出现在 missing 里）。"""
    p = ledger_path(data_dir)
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for entry in payload.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        asset = entry.get("asset")
        if not isinstance(asset, str):
            continue
        dates = [str(d)[:10] for d in (entry.get("dates") or [])]
        if dates:
            out.setdefault(asset, {"dates": set(), "reason": entry.get("reason", ""),
                                   "reason_code": entry.get("reason_code", "")})
            out[asset]["dates"].update(dates)
    return out


def record_unrecoverable(
    data_dir: Path,
    asset: str,
    dates: list[str],
    *,
    reason_code: str,
    reason: str,
    evidence: str,
) -> dict[str, Any]:
    """登记不可补缺口（幂等合并）。只接受已证实的源窗口/无历史接口理由。"""
    p = ledger_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            payload = {}
    except (OSError, json.JSONDecodeError, UnicodeError):
        payload = {}
    entries: list[dict[str, Any]] = [
        e for e in (payload.get("entries") or []) if isinstance(e, dict)
    ]
    existing = next(
        (e for e in entries if e.get("asset") == asset and e.get("reason_code") == reason_code),
        None,
    )
    if existing is None:
        entries.append({
            "asset": asset, "dates": [], "reason_code": reason_code,
            "reason": reason, "evidence": evidence,
            "recorded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        })
        existing = entries[-1]
    merged = sorted(set(existing.get("dates") or []) | {str(d)[:10] for d in dates})
    existing["dates"] = merged
    payload = {"schema_version": LEDGER_SCHEMA_VERSION, "entries": entries}
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    return existing


def unrecoverable_dates(data_dir: Path, asset: str) -> set[str]:
    got = load_ledger(data_dir).get(asset)
    return set(got["dates"]) if got else set()


@dataclass(frozen=True)
class CoverageSpec:
    key: str
    path: str
    label: str
    layout: str  # daily_dir | month_or_day_dir | daily_file_json | daily_file_parquet | single_parquet
    available_from: str
    #: None = 每个交易日都应有；False = 稀疏资产（只按实际分区对账，不算 missing）
    dense: bool = True
    #: 额外排除的日期（例如建库前/源窗口外的边界，必须写明理由的 ledger 之外硬边界）
    exclude_before: str | None = None
    notes: str = ""


#: 参与覆盖对账的本地时间序列资产（与 scripts/data_maintenance_audit.py 的 REGISTRY
#: 用同一 asset key；那份管「四道维护」，这份管「应有覆盖 vs 实有」，不是两套登记）。
COVERAGE_SPECS: tuple[CoverageSpec, ...] = (
    CoverageSpec("kline_daily", "kline_daily", "个股日K", "month_or_day_dir", "2005-01-04",
                 notes="月分区+近期日分区；月分区无 manifest 时读当月 date 列"),
    CoverageSpec("kline_daily_enriched", "kline_daily_enriched", "个股enriched", "daily_dir", "2005-01-04"),
    CoverageSpec("kline_index_daily", "kline_index_daily", "指数日K", "daily_dir", "1990-12-19",
                 notes="长历史来自 backfill_20261117/index_daily_full（1990-12-19~2025-11-03 回填）"),
    CoverageSpec("kline_index_enriched", "kline_index_enriched", "指数enriched", "daily_dir", "1990-12-19"),
    CoverageSpec("kline_etf_daily", "kline_etf_daily", "ETF日K", "daily_dir", "2005-02-23",
                 notes="长历史来自 backfill_20261204/etf_daily_full"),
    CoverageSpec("kline_etf_enriched", "kline_etf_enriched", "ETFenriched", "daily_dir", "2005-02-23"),
    CoverageSpec("kline_minute", "kline_minute", "分钟K(1min)", "daily_dir", "2026-06-18",
                 notes="TDX 源约 98 交易日滚动深度；更早部分仅有本地归档"),
    CoverageSpec("kline_5min", "kline_5min", "5分钟K", "daily_dir", "2024-09-02"),
    CoverageSpec("kline_15min", "kline_15min", "15分钟K", "daily_dir", "2024-09-02"),
    CoverageSpec("kline_30min", "kline_30min", "30分钟K", "daily_dir", "2024-09-02"),
    CoverageSpec("kline_60min", "kline_60min", "60分钟K", "daily_dir", "2024-09-02"),
    CoverageSpec("depth5", "depth5", "五档盘口", "daily_dir", "2026-11-12",
                 notes="实时快照，无历史接口（源窗口=服务上线日）"),
    CoverageSpec("depth5_touch", "depth5_touch", "盘口触达", "daily_dir", "2026-11-23"),
    CoverageSpec("dragon_tiger", "dragon_tiger", "龙虎榜", "daily_file_json", "2025-11-12",
                 notes="fuyao 一年滚动窗口"),
    CoverageSpec("dragon_tiger_seats", "dragon_tiger_seats", "龙虎榜席位", "daily_file_parquet", "2025-11-12"),
    CoverageSpec("limit_up_pool", "limit_up_pool", "涨停池", "daily_file_parquet", "2025-11-19"),
    CoverageSpec("regime_history", "regime_history", "市场环境", "single_parquet", "2005-01-04"),
    CoverageSpec("mainline_history", "mainline_history", "市场主线", "single_parquet", "2005-01-04",
                 dense=False, notes="稀疏产物：只有出现主线题材的交易日才有行"),
)


def _today() -> date:
    return datetime.now().date()


def _calendar(data_dir: Path, specs: tuple[CoverageSpec, ...]) -> list[str]:
    """应有交易日（升序 ISO）。

    以 kline_daily_enriched 的日分区为主日历（2005+）；若能读到指数 backfill 包，
    用 000001.SH 的日期补 2005 前的历史交易日元数据（指数/ETF 长历史用）。
    """
    root = Path(data_dir) / "kline_daily_enriched"
    days: set[str] = set()
    if root.exists():
        for p in root.iterdir():
            m = _DATE_DIR.fullmatch(p.name)
            if p.is_dir() and m:
                days.add(m.group(1))
    # 2005 前的「主日历」：优先用长期维护的 index_history 底座（8786 天，与
    # 本地 enriched 日历并起来正好是 A 股完整交易日集合），退回 backfill 包
    # （临时产物可能被清理，不能让它成为唯一日历权威）。
    pre: Path | None = Path(data_dir) / "index_history" / "000001.SH.parquet"
    if not pre.exists():
        alt = Path(data_dir) / "backfill_20261117" / "index_daily_full.parquet"
        pre = alt if alt.exists() else None
    if pre is not None and days:
        try:
            head = pl.scan_parquet(str(pre))
            if "symbol" in head.collect_schema().names():
                head = head.filter(pl.col("symbol") == "000001.SH")
            head = head.select("date").collect()
            for v in head["date"].drop_nulls().unique().to_list():
                days.add(str(v)[:10])
        except Exception:  # noqa: BLE001 — 补日历失败不影响主机日历
            pass
    return sorted(days)


def _actual_days(data_dir: Path, spec: CoverageSpec, *, calendar: list[str] | None = None) -> set[str]:
    root = Path(data_dir) / spec.path
    if not root.exists():
        return set()
    out: set[str] = set()
    if spec.layout == "daily_dir":
        for p in root.iterdir():
            m = _DATE_DIR.fullmatch(p.name)
            if p.is_dir() and m:
                out.add(m.group(1))
    elif spec.layout == "month_or_day_dir":
        for p in root.iterdir():
            if not p.is_dir():
                continue
            m = _DATE_DIR.fullmatch(p.name)
            if m:
                out.add(m.group(1))
                continue
            mm = _MONTH_DIR.fullmatch(p.name)
            if not mm:
                continue
            month = mm.group(1)
            manifest = p / "manifest.json"
            if manifest.exists():
                try:
                    mj = json.loads(manifest.read_text(encoding="utf-8"))
                    out.update(str(d)[:10] for d in (mj.get("days") or []))
                    continue
                except (OSError, json.JSONDecodeError, TypeError):
                    pass
            # 老月分区无 manifest：读当月 part-stream-*.parquet 的 date 列（只读这一列）
            try:
                fs = sorted(p.glob("*.parquet"))
                if fs:
                    df = pl.scan_parquet([str(f) for f in fs]).select("date").collect()
                    out.update(str(v)[:10] for v in df["date"].drop_nulls().unique().to_list())
            except Exception:  # noqa: BLE001 — 读不出按无覆盖（会在 missing 里点名该月）
                continue
    elif spec.layout in ("daily_file_json", "daily_file_parquet"):
        for p in root.iterdir():
            m = _DATE_FILE.fullmatch(p.name)
            if p.is_file() and m:
                out.add(m.group(1))
    elif spec.layout == "single_parquet":
        f = root / "part.parquet"
        if f.exists():
            try:
                df = pl.scan_parquet(str(f)).select("date").collect()
                out.update(str(v)[:10] for v in df["date"].drop_nulls().unique().to_list())
            except Exception:  # noqa: BLE001
                pass
    return out


def _parquet_rows(path: Path) -> int | None:
    """parquet 元数据行数（不读数据本体）。"""
    try:
        import pyarrow.parquet as pq

        return pq.ParquetFile(path).metadata.num_rows
    except Exception:  # noqa: BLE001
        return None


def _enriched_rows(data_dir: Path, day: str) -> int | None:
    p = Path(data_dir) / "kline_daily_enriched" / f"date={day}" / "part.parquet"
    if not p.exists():
        return None
    return _parquet_rows(p)


def partial_days(data_dir: Path, key: str, days: list[str]) -> list[str]:
    """指定日内资产在给定日期里的行/bar 级部分残缺日（parquet 元数据行数，秒级）。

    门槛：实际行数 < 同日 enriched 行数 × 该表每股应有 bar 数 × PARTIAL_RATIO。
    """
    bars = _INTRADAY_BARS.get(key)
    if bars is None or not days:
        return []
    root = Path(data_dir) / key
    bad: list[str] = []
    cache: dict[str, int | None] = {}
    for day in sorted(set(days)):
        active = cache.get(day)
        if active is None:
            active = _enriched_rows(data_dir, day)
            cache[day] = active
        if not active:
            continue
        rows = _parquet_rows(root / f"date={day}" / "part.parquet")
        if rows is None:
            bad.append(day)
            continue
        if rows < active * bars * PARTIAL_RATIO:
            bad.append(day)
    return bad


def _partial_days(data_dir: Path, spec: CoverageSpec, actual: set[str]) -> list[str]:
    """日内表行/bar 级部分残缺日（按 parquet 元数据行数快速判定）。"""
    return partial_days(data_dir, spec.key, sorted(actual))


@dataclass
class AssetCoverage:
    key: str
    label: str
    status: str  # ok | gap | unknown
    expected: int = 0
    actual: int = 0
    missing: list[str] = field(default_factory=list)
    partial: list[str] = field(default_factory=list)
    unrecoverable: list[str] = field(default_factory=list)
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key, "label": self.label, "status": self.status,
            "expected": self.expected, "actual": self.actual,
            "missing_count": len(self.missing), "missing": self.missing[:60],
            "partial_count": len(self.partial), "partial": self.partial[:60],
            "unrecoverable_count": len(self.unrecoverable),
            "unrecoverable": self.unrecoverable,
            "notes": self.notes,
        }


def scan(
    data_dir: Path,
    *,
    specs: tuple[CoverageSpec, ...] = COVERAGE_SPECS,
    only: str | None = None,
    today: date | None = None,
) -> list[AssetCoverage]:
    """对全部时间序列资产做日级 + partial 级对账。"""
    data_dir = Path(data_dir)
    cal = _calendar(data_dir, specs)
    last_day = cal[-1] if cal else None
    ledger = load_ledger(data_dir)
    out: list[AssetCoverage] = []
    for spec in specs:
        if only and only not in spec.key:
            continue
        if not (data_dir / spec.path).exists():
            out.append(AssetCoverage(spec.key, spec.label, "unknown", notes="目录不存在"))
            continue
        actual = _actual_days(data_dir, spec, calendar=cal)
        if not last_day:
            out.append(AssetCoverage(spec.key, spec.label, "unknown", notes="交易日历不可用"))
            continue
        if not spec.dense:
            out.append(AssetCoverage(
                spec.key, spec.label, "ok", expected=0, actual=len(actual),
                notes=spec.notes or "稀疏资产，不做日级对账",
            ))
            continue
        expected_days = [
            d for d in cal
            if d >= spec.available_from and d <= last_day
        ]
        unrecoverable = sorted(
            (ledger.get(spec.key, {}).get("dates") or set()) & set(expected_days)
        )
        missing = sorted(set(expected_days) - actual - set(unrecoverable))
        partial = sorted(set(_partial_days(data_dir, spec, actual - set(unrecoverable))))
        status = "ok" if not missing and not partial else "gap"
        out.append(AssetCoverage(
            spec.key, spec.label, status, expected=len(expected_days),
            actual=len(actual & set(expected_days)), missing=missing, partial=partial,
            unrecoverable=unrecoverable, notes=spec.notes,
        ))
    return out


def summary(items: list[AssetCoverage]) -> dict[str, Any]:
    return {
        "ok": sum(1 for i in items if i.status == "ok"),
        "gap": sum(1 for i in items if i.status == "gap"),
        "unknown": sum(1 for i in items if i.status == "unknown"),
        "recoverable_missing": sum(len(i.missing) for i in items),
        "partial": sum(len(i.partial) for i in items),
        "unrecoverable": sum(len(i.unrecoverable) for i in items),
        "assets": [i.to_dict() for i in items],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="本地数据覆盖契约对账")
    ap.add_argument("--data-dir", default=os.environ.get("TICK_DATA_DIR", "data"))
    ap.add_argument("--only", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    items = scan(Path(args.data_dir), only=args.only)
    rep = summary(items)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"{'':2} {'资产':26} {'应有':>5} {'实有':>5} {'可补缺':>5} {'部分残':>5} {'不可补':>5}")
        for i in items:
            mark = {"ok": "ok", "gap": "!!", "unknown": "??"}[i.status]
            print(f"{mark} {i.label:26} {i.expected:>5} {i.actual:>5} "
                  f"{len(i.missing):>5} {len(i.partial):>5} {len(i.unrecoverable):>5}")
            for d in i.missing[:8]:
                print(f"     missing {d}")
            for d in i.partial[:8]:
                print(f"     partial {d}")
        print(f"汇总: ok={rep['ok']} gap={rep['gap']} unknown={rep['unknown']} "
              f"可补缺日={rep['recoverable_missing']} 部分残日={rep['partial']} "
              f"不可补={rep['unrecoverable']}")
    return 0 if rep["gap"] == 0 and rep["unknown"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
