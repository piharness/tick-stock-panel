"""同花顺涨停池：解析、落盘、读取。

守三件事：
  1. 代码 → 带市场后缀的 symbol（与龙虎榜同一套推导）；
  2. epoch 秒 → 上海时区 HH:MM（接口给的是 UTC 秒，别直接当本地时间）；
  3. 落盘/读回不丢列，缺文件时页面路径返回空而不是抛错。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app.services import limit_up_pool as pool
from app.services.shortline_field import merge_reason_sources


def test_boards_of_variants():
    assert pool.boards_of("6天6板") == 6
    assert pool.boards_of("2连板") == 2
    assert pool.boards_of("首板") == 1
    assert pool.boards_of(None) == 1
    assert pool.boards_of("3天2板") == 2


def test_fmt_time_uses_shanghai_tz():
    ts = datetime(2026, 12, 3, 9, 31, tzinfo=timezone(timedelta(hours=8))).timestamp()
    assert pool._fmt_time(ts) == "09:31"
    assert pool._fmt_time(None) is None
    assert pool._fmt_time(0) is None


def test_normalize_row_maps_fields_and_percent():
    raw = {
        "code": "002274", "name": "华昌化工", "reason_type": "煤化工+化肥",
        "first_limit_up_time": datetime(2026, 12, 3, 14, 56, tzinfo=timezone(timedelta(hours=8))).timestamp(),
        "last_limit_up_time": None, "open_num": 2, "high_days": "3天2板",
        "limit_up_type": "换手板", "order_amount": 1.5e7, "turnover_rate": 5.2,
        "currency_value": 4.6e9, "change_rate": 10.0897, "limit_up_suc_rate": 0.8,
    }
    row = pool.normalize_row(raw)
    assert row is not None
    assert row["symbol"] == "002274.SZ"
    assert row["first_seal"] == "14:56"
    assert row["opens"] == 2 and row["boards"] == 2
    assert abs(row["change_pct"] - 0.100897) < 1e-9   # 接口给百分数，落盘统一成小数
    assert row["limit_type"] == "换手板"


def test_normalize_row_drops_unknown_code():
    assert pool.normalize_row({"code": None, "name": "?"}) is None
    assert pool.normalize_row({"code": "ABC", "name": "?"}) is None


def test_write_and_load_roundtrip(tmp_path: Path):
    day = date(2026, 12, 3)
    rows = [
        {"symbol": "000001.SZ", "name": "平安银行", "reason": "银行+高股息", "first_seal": "09:31",
         "last_seal": "09:31", "opens": 0, "high_days": "首板", "boards": 1, "limit_type": "换手板",
         "seal_amount": 1e8, "turnover_rate": 1.2, "float_mcap": 2e11, "change_pct": 0.1, "suc_rate": 0.8},
    ]
    pool.write_day(tmp_path, day, rows)
    got = pool.load_day(tmp_path, day)
    assert got["000001.SZ"]["reason"] == "银行+高股息"
    assert got["000001.SZ"]["boards"] == 1
    assert pool.days_available(tmp_path) == [day]


def test_load_missing_day_is_empty(tmp_path: Path):
    assert pool.load_day(tmp_path, date(2026, 12, 3)) == {}
    assert pool.days_available(tmp_path) == []


def test_empty_day_is_written(tmp_path: Path):
    """空表也要落盘：记住「这天已经拉过且没有涨停」，避免每天重拉。"""
    day = date(2026, 12, 3)
    pool.write_day(tmp_path, day, [])
    assert pool.has_day(tmp_path, day)
    assert pool.load_day(tmp_path, day) == {}


def test_merge_reason_sources_prefers_pool():
    lhb = {"A": "龙虎榜原因", "B": "只有龙虎榜"}
    pool_rows = {
        "A": {"reason": "涨停池原因"},
        "C": {"reason": "只有涨停池"},
        "D": {"reason": None},
    }
    got = merge_reason_sources(lhb, pool_rows)
    assert got["A"] == "涨停池原因"
    assert got["B"] == "只有龙虎榜"
    assert got["C"] == "只有涨停池"
    assert "D" not in got


# ----------------------------------------------------------------------
# 只增不减：收盘后接口是增量发布的
# ----------------------------------------------------------------------
def test_should_replace_is_monotonic():
    """15:00 抓 37 只、16:10 抓 90 只 —— 必须允许后来的覆盖先到的。"""
    assert pool.should_replace(0, 37) is True      # 首次写入
    assert pool.should_replace(37, 90) is True     # 更完整，覆盖
    assert pool.should_replace(37, 37) is False    # 相同，不重写
    assert pool.should_replace(90, 37) is False    # 更少，判定未发布完，保留
    assert pool.should_replace(0, 0) is False      # 空，不写
    assert pool.should_replace(10, 0) is False     # 空，不覆盖


# ----------------------------------------------------------------------
# 只增不减：收盘后接口是增量发布的
# ----------------------------------------------------------------------
def test_should_replace_is_monotonic():
    """15:00 抓 37 只、16:10 抓 90 只 —— 必须允许后来的覆盖先到的。"""
    assert pool.should_replace(0, 37) is True      # 首次写入
    assert pool.should_replace(37, 90) is True     # 更完整，覆盖
    assert pool.should_replace(37, 37) is False    # 相同，不重写
    assert pool.should_replace(90, 37) is False    # 更少，判定未发布完，保留
    assert pool.should_replace(0, 0) is False      # 空，不写
    assert pool.should_replace(10, 0) is False     # 空，不覆盖
