"""缺口驱动的分钟同步起点 (_recent_gap_start) 测试。

背景: 增量起点 last_dt 只保证「接着最新时间戳往后拉」, 补不到时间轴中间的洞。
2026-11-29 实测 1778s 拉取落盘 0 行, 而 11-17~11-27 的缺口一行没动。
这里守住三件事: 无缺口不回溯、有缺口回溯到最早那天、回溯窗口有硬上限。
"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path

import polars as pl

from app.services import kline_sync
from app.services.kline_sync import _recent_gap_start


class _Repo:
    def __init__(self, data_dir: Path):
        class _Store:
            pass
        self.store = _Store()
        self.store.data_dir = data_dir


def _write_minute(minute_dir: Path, trade_date: str, symbols: list[str], bars: int) -> None:
    """写一个 date=YYYY-MM-DD 分钟分区, 每只 bars 根。"""
    d = minute_dir / f"date={trade_date}"
    d.mkdir(parents=True, exist_ok=True)
    t0 = _dt.datetime.fromisoformat(f"{trade_date}T09:31:00")
    rows = [(s, t0 + _dt.timedelta(minutes=i)) for s in symbols for i in range(bars)]
    pl.DataFrame({
        "symbol": [r[0] for r in rows],
        "datetime": [r[1] for r in rows],
        "open": [10.0] * len(rows),
        "high": [10.0] * len(rows),
        "low": [10.0] * len(rows),
        "close": [10.0] * len(rows),
        "volume": [1.0] * len(rows),
        "amount": [1.0] * len(rows),
    }).write_parquet(d / "part.parquet")


def test_no_gap_returns_none(tmp_path):
    """所有显式日期都满 240 根 → 不回溯(维持原增量行为)。"""
    minute_dir = tmp_path / "kline_minute"
    for ds in ("2026-10-19", "2026-10-20"):
        _write_minute(minute_dir, ds, ["600519.SH"], 240)
    assert _recent_gap_start(_Repo(tmp_path), 2) is None


def test_gap_returns_earliest_gap_day_midnight(tmp_path):
    """最近窗口里有残缺日 → 返回最早那天 0 点(覆盖全天, 不是缺口时刻)。"""
    minute_dir = tmp_path / "kline_minute"
    _write_minute(minute_dir, "2026-10-19", ["600519.SH"], 240)
    _write_minute(minute_dir, "2026-10-20", ["600519.SH"], 100)   # 残缺
    got = _recent_gap_start(_Repo(tmp_path), 2)
    assert got is not None
    assert got.date() == _dt.date(2026, 10, 20)
    assert (got.hour, got.minute) == (0, 0)
    assert got.tzinfo is not None       # 北京时区 aware, 与 last_dt 同口径可比较


def test_lookback_is_capped(tmp_path, monkeypatch):
    """缺口在窗口之外 → 不回溯。上限存在的理由: 每多一页多 ~30 分钟同步。"""
    minute_dir = tmp_path / "kline_minute"
    _write_minute(minute_dir, "2026-10-13", ["600519.SH"], 100)   # 缺口在 4 天前
    _write_minute(minute_dir, "2026-10-19", ["600519.SH"], 240)
    _write_minute(minute_dir, "2026-10-20", ["600519.SH"], 240)

    # 请求 5 天也只扫最近 2 个分区(_MINUTE_GAP_LOOKBACK_DAYS)
    assert _recent_gap_start(_Repo(tmp_path), 5) is None

    # 窗口逻辑本身是对的: 放开上限才看得到那天 —— 钉住 2 纯粹是为了成本。
    monkeypatch.setattr(kline_sync, "_MINUTE_GAP_LOOKBACK_DAYS", 10)
    got = _recent_gap_start(_Repo(tmp_path), 10)
    assert got is not None and got.date() == _dt.date(2026, 10, 13)


def test_empty_minute_dir_returns_none(tmp_path):
    assert _recent_gap_start(_Repo(tmp_path), 2) is None
