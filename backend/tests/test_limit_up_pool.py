"""同花顺涨停池：解析、落盘、读取。

守三件事：
  1. 代码 → 带市场后缀的 symbol（与龙虎榜同一套推导）；
  2. epoch 秒 → 上海时区 HH:MM（接口给的是 UTC 秒，别直接当本地时间）；
  3. 落盘/读回不丢列，缺文件时页面路径返回空而不是抛错。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from app.jobs import daily_pipeline as dp
from app.jobs.reconciler import Reconciler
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


def test_should_replace_allows_same_rows_with_more_reasons():
    """原因可能后于名单发布；同 row 数但原因变多时必须能修复覆盖率。"""
    assert pool.should_replace(
        10, 10, existing_reasons=8, new_reasons=9,
    ) is True
    assert pool.should_replace(
        10, 10, existing_reasons=9, new_reasons=8,
    ) is False


# ----------------------------------------------------------------------
# 产出物验收：硬门槛 + 近 20 交易日中位数软异常
# ----------------------------------------------------------------------
def _rows(n: int, reasoned: int | None = None) -> list[dict]:
    reasoned = n if reasoned is None else reasoned
    return [
        {"symbol": f"{i:06d}.SZ", "reason": "测试原因" if i < reasoned else None}
        for i in range(n)
    ]


def _previous_days(day: date, count: int = 20) -> list[date]:
    out = []
    cursor = day
    while len(out) < count:
        cursor -= timedelta(days=1)
        if cursor.weekday() < 5:
            out.append(cursor)
    return out


def _write_history(data_dir: Path, day: date, n: int, *, count: int = 20) -> None:
    for previous in _previous_days(day, count):
        pool.write_day(data_dir, previous, _rows(n))


def test_quality_rejects_missing_empty_and_low_reason_coverage(tmp_path):
    day = date(2026, 12, 4)
    missing = pool.quality_report(tmp_path, day)
    assert missing["ready"] is False and missing["rows"] == 0

    pool.write_day(tmp_path, day, [])
    empty = pool.quality_report(tmp_path, day)
    assert empty["ok"] is False and empty["reason_rate"] == 0

    pool.write_day(tmp_path, day, _rows(10, reasoned=8))
    low_reasons = pool.quality_report(tmp_path, day)
    assert low_reasons["ok"] is False
    assert low_reasons["reason_rate"] == 0.8

    pool.write_day(tmp_path, day, _rows(10, reasoned=9))
    boundary = pool.quality_report(tmp_path, day)
    assert boundary["ready"] is True, "90% 是验收边界，不是必须高于 90%"
    assert boundary["suspicious"] is False, "没有历史基线时不猜异常"


def test_quality_marks_large_median_deviation_suspicious_not_invalid(tmp_path):
    day = date(2026, 12, 4)
    _write_history(tmp_path, day, 80)
    pool.write_day(tmp_path, day, _rows(39))

    low = pool.quality_report(tmp_path, day)
    assert low["ok"] is True, "行数与原因覆盖率的硬门槛仍通过"
    assert low["suspicious"] is True
    assert low["ready"] is False, "可疑要继续重试"
    assert low["median_rows"] == 80 and low["median_samples"] == 20
    assert low["row_ratio"] == 39 / 80

    pool.write_day(tmp_path, day, _rows(40))
    assert pool.quality_report(tmp_path, day)["ready"] is True, "0.5× 是正常边界"

    pool.write_day(tmp_path, day, _rows(161))
    high = pool.quality_report(tmp_path, day)
    assert high["ok"] is True and high["suspicious"] is True
    assert high["ready"] is False, "异常放大也标可疑，但不否认它是有效产出"


def test_quality_baseline_excludes_today_and_days_before_the_20_day_window(tmp_path):
    day = date(2026, 12, 4)
    _write_history(tmp_path, day, 80)
    oldest = _previous_days(day, 21)[-1]
    pool.write_day(tmp_path, oldest, _rows(1000))
    pool.write_day(tmp_path, day, _rows(80))

    report = pool.quality_report(tmp_path, day)
    assert report["median_rows"] == 80
    assert report["median_samples"] == 20
    assert report["ready"] is True


def _pool_env(monkeypatch, tmp_path, *, phase="closed"):
    day = date(2026, 12, 4)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "cn_today", lambda: day)
    monkeypatch.setattr(dp, "cn_now", lambda: datetime(2026, 12, 4, 16, 30))
    monkeypatch.setattr(
        dp, "_expected_session_and_phase", lambda _data_dir: (day.isoformat(), phase),
    )
    return repo, day


def test_limit_up_pool_due_needs_close_and_trading_calendar(monkeypatch, tmp_path):
    repo, _day = _pool_env(monkeypatch, tmp_path, phase="pre_close")
    item = dp._limit_up_pool_reconciler_item(repo)
    assert item.due()[0] is False

    repo, _day = _pool_env(monkeypatch, tmp_path, phase="holiday")
    item = dp._limit_up_pool_reconciler_item(repo)
    assert item.due()[0] is False

    repo, _day = _pool_env(monkeypatch, tmp_path)
    item = dp._limit_up_pool_reconciler_item(repo)
    assert item.due() == (True, "")


def test_limit_up_pool_verify_reads_expected_days_artifact(monkeypatch, tmp_path):
    repo, day = _pool_env(monkeypatch, tmp_path)
    item = dp._limit_up_pool_reconciler_item(repo)
    assert item.verify() is False

    pool.write_day(tmp_path, day, _rows(10))
    assert item.verify() is True

    monkeypatch.setattr(
        dp, "_expected_session_and_phase", lambda _data_dir: ("2026-12-07", "closed"),
    )
    assert item.verify() is False, "不能拿昨天的成品冒充下一交易日的成品"


def test_limit_up_pool_produce_enriches_reasons_at_the_same_row_count(monkeypatch, tmp_path):
    repo, day = _pool_env(monkeypatch, tmp_path)
    pool.write_day(tmp_path, day, _rows(10, reasoned=8))
    monkeypatch.setattr(pool, "fetch_day", lambda _day: _rows(10, reasoned=10))
    monkeypatch.setattr(
        dp, "_run_tracked",
        lambda fn, *_a, **_k: fn().get("status") != "failed",
    )

    item = dp._limit_up_pool_reconciler_item(repo)
    assert item.produce() is True
    report = pool.quality_report(tmp_path, day)
    assert report["rows"] == 10 and report["reason_rate"] == 1.0


def test_limit_up_pool_suspicious_output_is_kept_and_retried_without_shrinking(
    monkeypatch, tmp_path,
):
    repo, day = _pool_env(monkeypatch, tmp_path)
    _write_history(tmp_path, day, 80)
    pool.write_day(tmp_path, day, _rows(20))
    fetched = {"rows": 39}
    monkeypatch.setattr(pool, "fetch_day", lambda _day: _rows(fetched["rows"]))
    monkeypatch.setattr(
        dp, "_run_tracked",
        lambda fn, *_a, **_k: fn().get("status") != "failed",
    )
    item = dp._limit_up_pool_reconciler_item(repo)

    class _Clock:
        now = 1000.0

        def __call__(self):
            return self.now

    clock = _Clock()
    rec = Reconciler([item], clock=clock)
    assert rec.tick()[0]["action"] == "failed", "可疑产出要进入退避，而不是假装验收完成"
    assert pool.quality_report(tmp_path, day)["rows"] == 39, "更完整的可疑快照仍可使用"

    fetched["rows"] = 10
    clock.now += 60
    assert rec.tick()[0]["action"] == "backoff"
    clock.now += 240
    assert rec.tick()[0]["action"] == "failed"
    assert pool.quality_report(tmp_path, day)["rows"] == 39, "较少的新快照绝不能冲掉已有数据"
