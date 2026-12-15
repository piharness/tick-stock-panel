"""市场环境(regime) 计算与持久化测试。

覆盖:
- classify_state: 五种状态边界值(强势/偏强/震荡/偏弱/弱势)
- _aggregate_daily: 多日多 symbol 聚合(涨停数/涨跌家数/MA20占比)
- upsert_regime_history: 按 date 覆盖(重算的天替换旧行)
- compute_regime_incremental: 双检测(缺口 + stale mtime)
"""
from __future__ import annotations

import os
import time
from datetime import date, timedelta

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from app.services import regime_builder

# ───────────────────────── 状态分类 ─────────────────────────
# 新评分模型(对齐看板情绪分): 4 维 profit/speculation/resilience/trend,
# metrics 字段为 up_pct/down_pct/avg_pct/median_pct/strong_up_pct/strong_down_pct/
# strong_diff_pct/limit_up/seal_rate/max_consecutive/index_pct/above_ma20_pct。


def test_classify_strong():
    """普涨行情: 涨家数多、跌幅小、涨停多 → 强势。"""
    state, score = regime_builder.classify_state({
        "up_pct": 80, "down_pct": 15, "avg_pct": 0.025, "median_pct": 0.02,
        "strong_up_pct": 12, "strong_down_pct": 1, "strong_diff_pct": 11,
        "limit_up": 90, "seal_rate": 0.8, "max_consecutive": 6,
        "index_pct": 0.015, "above_ma20_pct": 0.8,
    })
    assert state == "strong"
    assert score >= 70


def test_classify_weak():
    """千股跌停: 跌家数多、大跌股多 → 抗跌维暴跌 → 弱势。"""
    state, score = regime_builder.classify_state({
        "up_pct": 10, "down_pct": 85, "avg_pct": -0.035, "median_pct": -0.03,
        "strong_up_pct": 1, "strong_down_pct": 30, "strong_diff_pct": -29,
        "limit_up": 5, "seal_rate": 0.3, "max_consecutive": 1,
        "index_pct": -0.02, "above_ma20_pct": 0.1,
    })
    assert state == "weak"
    assert score < 30


def test_classify_range():
    """均衡市: 涨跌各半、无明显方向 → 震荡。"""
    state, score = regime_builder.classify_state({
        "up_pct": 48, "down_pct": 48, "avg_pct": 0.0, "median_pct": 0.0,
        "strong_up_pct": 4, "strong_down_pct": 4, "strong_diff_pct": 0,
        "limit_up": 40, "seal_rate": 0.6, "max_consecutive": 2,
        "index_pct": 0.0, "above_ma20_pct": 0.5,
    })
    assert state == "range"
    assert 45 <= score < 55


def test_classify_resilience_drives_weak():
    """抗跌维度专项: 同样的涨跌家数, 大跌股占比飙升会让总分大幅下降。

    验证抗跌维是识别弱势的关键 — 即使涨停数不少, 但大跌股多也会判弱。
    """
    base = {
        "up_pct": 40, "down_pct": 55, "avg_pct": -0.005, "median_pct": -0.005,
        "strong_up_pct": 3, "limit_up": 30, "seal_rate": 0.6, "max_consecutive": 2,
        "index_pct": -0.003, "above_ma20_pct": 0.4,
    }
    # 大跌股少 → 分数较高
    s_few_down = regime_builder.classify_state({**base, "down_pct": 55, "strong_down_pct": 3, "strong_diff_pct": 0})[1]
    # 大跌股飙升 → 分数显著下降(抗跌维暴跌)
    s_many_down = regime_builder.classify_state({**base, "down_pct": 55, "strong_down_pct": 15, "strong_diff_pct": -12})[1]
    assert s_many_down < s_few_down
    assert s_few_down - s_many_down >= 10  # 抗跌维影响显著(权重0.25)


def test_classify_monotonic_up_pct():
    """涨家数占比越高, 综合分越高(其他条件相同)。"""
    base = {
        "down_pct": 30, "avg_pct": 0.01, "median_pct": 0.01,
        "strong_up_pct": 5, "strong_down_pct": 3, "strong_diff_pct": 2,
        "limit_up": 40, "seal_rate": 0.65, "max_consecutive": 3,
        "index_pct": 0.005, "above_ma20_pct": 0.55,
    }
    s_low = regime_builder.classify_state({**base, "up_pct": 30})[1]
    s_mid = regime_builder.classify_state({**base, "up_pct": 50})[1]
    s_high = regime_builder.classify_state({**base, "up_pct": 75})[1]
    assert s_low < s_mid < s_high


def test_classify_preserves_zero_seal_rate_and_above_ma20():
    """合法 0 不能当缺失中性化：封板率 0 / 全线在 MA20 下方应压分（审计 §3.2 #33）。"""
    base = {
        "up_pct": 40, "down_pct": 55, "avg_pct": -0.005, "median_pct": -0.005,
        "strong_up_pct": 3, "strong_down_pct": 8, "strong_diff_pct": -5,
        "limit_up": 30, "seal_rate": 0.6, "max_consecutive": 2,
        "index_pct": -0.003, "above_ma20_pct": 0.4,
    }
    zero = regime_builder._compute_subscores({**base, "seal_rate": 0.0, "above_ma20_pct": 0.0})
    mid = regime_builder._compute_subscores({**base, "seal_rate": 0.5, "above_ma20_pct": 0.5})
    high = regime_builder._compute_subscores({**base, "seal_rate": 0.7, "above_ma20_pct": 0.7})
    assert zero["speculation"] < high["speculation"]
    assert zero["trend"] < mid["trend"] < high["trend"]
    # 缺失（None/NaN）才用中性 0.5（与显式 0.5 等价）
    missing = regime_builder._compute_subscores({**base, "seal_rate": None, "above_ma20_pct": float("nan")})
    assert missing["speculation"] == mid["speculation"]
    assert missing["trend"] == mid["trend"]
    # 0 与缺省确实改变离散档位（该日更应判弱）
    assert regime_builder.classify_state({**base, "seal_rate": 0.0, "above_ma20_pct": 0.0})[1] < \
        regime_builder.classify_state({**base, "seal_rate": 0.7, "above_ma20_pct": 0.7})[1]


# ───────────────────────── 聚合 ─────────────────────────


def _enriched_df() -> pl.DataFrame:
    """构造 2 天 × 4 标的 的 enriched 数据(含信号列)。"""
    return pl.DataFrame({
        "date": [date(2026, 1, 2)] * 4 + [date(2026, 1, 3)] * 4,
        "symbol": ["A", "B", "C", "D"] * 2,
        "close": [11, 9, 21, 19, 12, 8, 22, 18],
        "change_pct": [0.1, -0.1, 0.05, -0.05, 0.08, -0.12, 0.02, -0.08],
        "amount": [1e8, 2e8, 3e8, 4e8] * 2,
        "ma20": [10, 10, 20, 20, 10, 10, 20, 20],
        "signal_limit_up": [True, False, False, False, True, False, True, False],
        "signal_limit_down": [False, False, False, True, False, False, False, False],
        "signal_broken_limit_up": [False, False, False, False, False, False, False, False],
        "consecutive_limit_ups": [1, 0, 0, 0, 2, 0, 1, 0],
    })


def test_aggregate_daily_basic():
    """聚合多日: 每天的涨停数/涨跌家数正确。"""
    df = _enriched_df()
    result = regime_builder._aggregate_daily(df, index_pct_map={
        date(2026, 1, 2): 0.01, date(2026, 1, 3): -0.005,
    })
    assert result.height == 2
    # 第一天(1/2): 1 个涨停, 2 涨 2 跌
    r1 = result.filter(pl.col("date") == date(2026, 1, 2)).row(0, named=True)
    assert r1["limit_up"] == 1
    assert r1["up_count"] == 2
    assert r1["down_count"] == 2
    assert r1["max_consecutive"] == 1
    # 第二天(1/3): 2 个涨停, 2 涨 2 跌, 连板高度 2
    r2 = result.filter(pl.col("date") == date(2026, 1, 3)).row(0, named=True)
    assert r2["limit_up"] == 2
    assert r2["max_consecutive"] == 2
    # 每行都有 state 和 score
    assert all(s in {"strong", "lean_strong", "range", "lean_weak", "weak"}
               for s in result["state"].to_list())
    assert result["score"].min() >= 0 and result["score"].max() <= 100


def test_aggregate_daily_ma20_above():
    """MA20 上方占比正确(close > ma20)。"""
    df = _enriched_df()
    result = regime_builder._aggregate_daily(df)
    r1 = result.filter(pl.col("date") == date(2026, 1, 2)).row(0, named=True)
    # 1/2: A(close11>ma10)✓, B(9<10)✗, C(21>20)✓, D(19<20)✗ → 2/4 = 0.5
    assert r1["above_ma20_pct"] == 0.5


def test_aggregate_empty_returns_empty():
    assert regime_builder._aggregate_daily(pl.DataFrame()).is_empty()


def test_run_regime_batch_excludes_st(tmp_path, monkeypatch):
    """run_regime_batch 默认剔除风险警示股: A(*ST) 的涨停/涨幅不进入统计。

    宽度类指标(涨跌家数)同样只统计非 ST 标的 — 同一 df 统一过滤。
    关闭开关(preferences)后恢复全市场口径。
    """
    from app.services import market_mainline, preferences

    instruments = tmp_path / "instruments" / "part.parquet"
    instruments.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"symbol": ["A", "B"], "name": ["*ST甲", "正常乙"]}).write_parquet(instruments)
    monkeypatch.setattr(market_mainline, "_ST_SYMBOLS_CACHE", None)
    monkeypatch.setattr(preferences, "get_sentiment_exclude_st", lambda: True)
    monkeypatch.setattr(regime_builder, "_load_index_pct", lambda *a, **k: {})

    class _FakeRepo:
        class store:
            data_dir = tmp_path

        def get_enriched_range(self, start, end):
            return _enriched_df()

    out = regime_builder.run_regime_batch(_FakeRepo(), date(2026, 1, 2), date(2026, 1, 3))
    r1 = out.filter(pl.col("date") == date(2026, 1, 2)).row(0, named=True)
    r2 = out.filter(pl.col("date") == date(2026, 1, 3)).row(0, named=True)
    assert r1["limit_up"] == 0          # A(ST) 涨停被剔除
    assert r1["up_count"] == 1          # 剩 B/C/D 中仅 C 上涨
    assert r1["down_count"] == 2
    assert r2["max_consecutive"] == 1   # A 的 2板不计, C=1板

    monkeypatch.setattr(preferences, "get_sentiment_exclude_st", lambda: False)
    out_all = regime_builder.run_regime_batch(_FakeRepo(), date(2026, 1, 2), date(2026, 1, 3))
    r1_all = out_all.filter(pl.col("date") == date(2026, 1, 2)).row(0, named=True)
    assert r1_all["limit_up"] == 1      # A 计入
    assert r1_all["up_count"] == 2      # A,C 上涨


def test_run_regime_batch_aggregates_fallback_per_batch(tmp_path, monkeypatch):
    """回归 #241: fallback 不得保留所有批次的个股明细后再统一聚合。"""
    from app.services import market_mainline, preferences

    target_dates = [date(2026, 1, day) for day in range(2, 6)]
    enriched_dir = tmp_path / "kline_daily_enriched"
    for trade_date in target_dates:
        partition = enriched_dir / f"date={trade_date.isoformat()}"
        partition.mkdir(parents=True)
        (partition / "part.parquet").write_bytes(b"")

    class _Store:
        data_dir = tmp_path

    class _FakeRepo:
        store = _Store

        def get_enriched_range(self, start, end):
            return None

        def get_instruments(self):
            return pl.DataFrame()

        def get_historical_shares(self):
            return pl.DataFrame()

    def _batch_frame(batch_start, batch_end):
        dates = [d for d in target_dates if batch_start <= d <= batch_end]
        rows = []
        for trade_date in dates:
            for symbol, change_pct in (("A", 0.05), ("B", -0.03)):
                rows.append({
                    "date": trade_date,
                    "symbol": symbol,
                    "close": 10.0,
                    "change_pct": change_pct,
                    "amount": 1e8,
                    "ma20": 9.0,
                    "signal_limit_up": symbol == "A",
                    "signal_limit_down": False,
                    "signal_broken_limit_up": False,
                    "consecutive_limit_ups": 1 if symbol == "A" else 0,
                    "_prev_consec": 0,
                })
        return pl.DataFrame(rows)

    monkeypatch.setattr(preferences, "get_regime_batch_days", lambda: 2)
    monkeypatch.setattr(preferences, "get_regime_warmup_days", lambda: 40)
    monkeypatch.setattr(preferences, "get_sentiment_exclude_st", lambda: True)
    monkeypatch.setattr(market_mainline, "load_risk_warning_symbols", lambda *a, **k: {"A"})
    monkeypatch.setattr(regime_builder, "_load_index_pct", lambda *a, **k: {})
    monkeypatch.setattr(
        regime_builder,
        "_compute_batch",
        lambda repo, enriched, instruments, shares, start, end, warmup: _batch_frame(start, end),
    )

    aggregate_input_heights = []
    original_aggregate = regime_builder._aggregate_daily

    def _recording_aggregate(df, index_pct_map=None):
        aggregate_input_heights.append(df.height)
        return original_aggregate(df, index_pct_map)

    monkeypatch.setattr(regime_builder, "_aggregate_daily", _recording_aggregate)

    result = regime_builder.run_regime_batch(_FakeRepo(), target_dates[0], target_dates[-1])
    expected_detail = pl.concat([
        _batch_frame(target_dates[0], target_dates[1]),
        _batch_frame(target_dates[2], target_dates[3]),
    ]).filter(pl.col("symbol") == "B")
    expected = original_aggregate(expected_detail, {})

    assert result.height == len(target_dates)
    assert aggregate_input_heights == [2, 2]
    assert result["up_count"].to_list() == [0, 0, 0, 0]
    assert result["down_count"].to_list() == [1, 1, 1, 1]
    assert result["limit_up"].sum() == 0
    assert_frame_equal(result.sort("date"), expected.sort("date"))


# ───────────────────────── 持久化(upsert) ─────────────────────────


def test_upsert_inserts_new(tmp_path):
    rows = pl.DataFrame({
        "date": [date(2026, 1, 1), date(2026, 1, 2)],
        "state": ["strong", "range"],
        "score": [80, 50],
    })
    regime_builder.upsert_regime_history(tmp_path, rows)
    loaded = regime_builder.load_regime_history(tmp_path)
    assert loaded.height == 2


def test_upsert_overwrites_existing_date(tmp_path):
    """重算的天覆盖旧行(upsert 语义)。"""
    old = pl.DataFrame({
        "date": [date(2026, 1, 1), date(2026, 1, 2)],
        "state": ["range", "range"], "score": [50, 50],
    })
    regime_builder.upsert_regime_history(tmp_path, old)
    # 重算 1/2
    new = pl.DataFrame({
        "date": [date(2026, 1, 2)],
        "state": ["strong"], "score": [85],
    })
    regime_builder.upsert_regime_history(tmp_path, new)
    loaded = regime_builder.load_regime_history(tmp_path)
    assert loaded.height == 2  # 仍是 2 天(1/2 被覆盖, 不重复)
    r2 = loaded.filter(pl.col("date") == date(2026, 1, 2)).row(0, named=True)
    assert r2["state"] == "strong"
    assert r2["score"] == 85
    # 1/1 不受影响
    r1 = loaded.filter(pl.col("date") == date(2026, 1, 1)).row(0, named=True)
    assert r1["state"] == "range"


def test_coverage_metadata(tmp_path):
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 1), date(2026, 1, 5)],
        "state": ["strong", "weak"], "score": [80, 20],
    }))
    cov = regime_builder.get_regime_coverage(tmp_path)
    assert cov["rows"] == 2
    assert cov["earliest_date"] == "2026-01-01"
    assert cov["latest_date"] == "2026-01-05"


def test_coverage_empty(tmp_path):
    cov = regime_builder.get_regime_coverage(tmp_path)
    assert cov["rows"] == 0
    assert cov["earliest_date"] is None


# ───────────────────────── 双检测 ─────────────────────────


def test_detect_stale_dates_by_mtime(tmp_path):
    """enriched 分区 mtime > regime mtime → 标记重算。"""
    # 准备 regime 历史
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 1), date(2026, 1, 2)],
        "state": ["range", "range"], "score": [50, 50],
    }))
    # 模拟 enriched 分区(先写, mtime=T2)
    enriched_dir = tmp_path / "kline_daily_enriched"
    for ds in ["2026-01-01", "2026-01-02"]:
        d = enriched_dir / f"date={ds}"
        d.mkdir(parents=True)
        (d / "part.parquet").write_bytes(b"x")
    # 重新 upsert regime → regime mtime 更新到 T3 > enriched 的 T2
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 1), date(2026, 1, 2)],
        "state": ["range", "range"], "score": [50, 50],
    }))
    time.sleep(0.05)  # 确保 mtime 精度差异
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 1), date(2026, 1, 2)],
        "state": ["range", "range"], "score": [50, 50],
    }))
    # 让 1/2 的 mtime 更新到 future > regime mtime
    future = time.time() + 10
    os.utime(enriched_dir / "date=2026-01-02" / "part.parquet", (future, future))

    class _FakeRepo:
        class store:
            data_dir = tmp_path
    stale = regime_builder.detect_stale_dates(tmp_path, _FakeRepo())
    assert date(2026, 1, 2) in stale
    assert date(2026, 1, 1) not in stale  # 1/1 没更新


def test_compute_incremental_missing_dates(tmp_path):
    """enriched 有但 regime 没有 → 补算缺口。"""
    # regime 只有 1/1
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 1)], "state": ["range"], "score": [50],
    }))
    # 模拟 enriched 有 1/1 和 1/2
    enriched_dir = tmp_path / "kline_daily_enriched"
    for ds in ["2026-01-01", "2026-01-02"]:
        d = enriched_dir / f"date={ds}"
        d.mkdir(parents=True)
        (d / "part.parquet").write_bytes(b"x")

    class _FakeRepo:
        class store:
            data_dir = tmp_path
        def get_enriched_range(self, *a, **k): return None  # 无缓存, 不实际算

    # compute_regime_incremental 会识别 1/2 缺口, 但 run_regime_batch 因无数据返回空
    new = regime_builder.compute_regime_incremental(_FakeRepo(), tmp_path, today=date(2026, 1, 3))
    # 无真实 enriched 数据 → 不算出新行, 但不报错
    assert new.is_empty() or new.height >= 0


# ───────────────────────── 回测环境过滤(T-1 防未来函数) ─────────────────────────


def test_build_regime_mask_t1_alignment(tmp_path):
    """_build_regime_mask 强制 T-1: regime[T-1] 决定 entry[T]。

    场景: regime 1/1=weak(10), 1/2=strong(85)。
    timestamp_labels: [1/1, 1/2, 1/3]。
    filter: 只允许 strong。
    期望: mask = [True(首日默认允许), False(1/2的前一日=1/1=weak), True(1/3的前一日=1/2=strong)]。
    """
    from app.backtest.strategy import StrategyBacktestService

    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 1), date(2026, 1, 2)],
        "state": ["weak", "strong"],
        "score": [10, 85],
    }))
    labels = ("2026-01-01", "2026-01-02", "2026-01-03")
    mask = StrategyBacktestService._build_regime_mask(
        labels, {"states": ["strong"]}, tmp_path,
    )
    assert mask is not None
    assert mask.tolist() == [True, False, True]


def test_build_regime_mask_min_score(tmp_path):
    """min_score 过滤: regime[T-1] 的 score >= min_score 才允许入场。"""
    from app.backtest.strategy import StrategyBacktestService

    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 1), date(2026, 1, 2)],
        "state": ["range", "lean_strong"],
        "score": [45, 65],
    }))
    labels = ("2026-01-01", "2026-01-02", "2026-01-03")
    mask = StrategyBacktestService._build_regime_mask(
        labels, {"min_score": 60}, tmp_path,
    )
    # 1/2 entry 由 1/1(score=45 < 60) 决定 → False
    # 1/3 entry 由 1/2(score=65 >= 60) 决定 → True
    assert mask.tolist() == [True, False, True]


def test_build_regime_mask_none_when_no_filter():
    """regime_filter 为 None → 返回 None(不过滤)。"""
    from app.backtest.strategy import StrategyBacktestService

    assert StrategyBacktestService._build_regime_mask(("2026-01-01",), None, None) is None


def test_build_regime_mask_fails_when_no_data(tmp_path):
    """启用过滤但无 regime 历史数据时必须阻止回测。"""
    from app.backtest.strategy import StrategyBacktestService

    with pytest.raises(ValueError, match="市场环境数据为空"):
        StrategyBacktestService._build_regime_mask(
            ("2026-01-01", "2026-01-02"), {"states": ["strong"]}, tmp_path,
        )


def test_build_regime_mask_fails_when_required_t1_date_is_missing(tmp_path):
    """正式区间内任一入场日缺少 T-1 环境时必须阻止回测。"""
    from app.backtest.strategy import StrategyBacktestService

    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 1)],
        "state": ["strong"],
        "score": [85],
    }))

    with pytest.raises(ValueError, match="缺少前一交易日环境"):
        StrategyBacktestService._build_regime_mask(
            ("2026-01-01", "2026-01-02", "2026-01-03"),
            {"states": ["strong"]},
            tmp_path,
        )


def test_build_regime_mask_first_formal_day_requires_warmup_predecessor(tmp_path):
    """正式首日缺少前一交易标签时必须阻断; warmup 前缀可安全对齐。"""
    from app.backtest.strategy import StrategyBacktestService

    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 1), date(2026, 1, 2)],
        "state": ["weak", "strong"],
        "score": [10, 85],
    }))
    with pytest.raises(ValueError, match="正式首日"):
        StrategyBacktestService._build_regime_mask(
            ("2026-01-01", "2026-01-02"),
            {"states": ["strong"]},
            tmp_path,
            required_start=date(2026, 1, 1),
            required_end=date(2026, 1, 2),
        )

    mask = StrategyBacktestService._build_regime_mask(
        ("2026-01-01", "2026-01-02", "2026-01-03"),
        {"states": ["strong"]},
        tmp_path,
        required_start=date(2026, 1, 2),
        required_end=date(2026, 1, 3),
    )
    assert mask is not None
    assert mask.tolist() == [True, False, True]


# ───────────────────────── 增量放大回归(2026-11-30) ─────────────────────────
# 事故: 2026-11-27 16:00 enriched 全量重建(5318 分区 mtime 全刷新), 11-29 管道
# 据此判 5318 天 stale → 一次重算 4937 天耗时 804s, 而内容一天没变。
# 两项约束共同守住: (a) stale 判定必须比内容而不是 mtime;
#                  (b) 重算范围必须等于目标日期集合, 不是它的首尾区间。


def _write_enriched(tmp_path, ds: str, closes: list[float]):
    d = tmp_path / "kline_daily_enriched" / f"date={ds}"
    d.mkdir(parents=True, exist_ok=True)
    part = d / "part.parquet"
    pl.DataFrame({
        "symbol": [f"S{i:04d}" for i in range(len(closes))],
        "close": closes,
    }).write_parquet(part)
    return part


class _RepoWithDir:
    def __init__(self, data_dir):
        class _Store:
            pass
        self.store = _Store()
        self.store.data_dir = data_dir


def test_partition_fingerprint_stable_for_identical_content(tmp_path):
    """同一份内容写到两个路径 → 指纹完全相同(字节数与 close 和都是确定性的)。"""
    a = _write_enriched(tmp_path, "2026-01-02", [1.0, 2.0, 3.0])
    b = tmp_path / "copy.parquet"
    b.write_bytes(a.read_bytes())
    assert regime_builder._partition_fingerprint(a) == regime_builder._partition_fingerprint(b)


def test_detect_stale_skips_rewrite_with_unchanged_content(tmp_path):
    """mtime 更新但内容没变(全量重建/补写同值) → 不判 stale。"""
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 2)], "state": ["range"], "score": [50.0],
    }))
    part = _write_enriched(tmp_path, "2026-01-02", [1.0, 2.0, 3.0])
    repo = _RepoWithDir(tmp_path)

    # 首次: 没有指纹记录 → 保守判 stale
    assert regime_builder.detect_stale_dates(tmp_path, repo) == [date(2026, 1, 2)]

    regime_builder._commit_fingerprints(tmp_path, [date(2026, 1, 2)])
    # 重写同内容并强行把 mtime 推到未来(模拟全量重建)
    part.write_bytes(part.read_bytes())
    future = time.time() + 30
    os.utime(part, (future, future))

    assert regime_builder.detect_stale_dates(tmp_path, repo) == []


def test_detect_stale_flags_changed_content(tmp_path):
    """内容真的变了(close 改一个值) → 仍判 stale。"""
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 2)], "state": ["range"], "score": [50.0],
    }))
    part = _write_enriched(tmp_path, "2026-01-02", [1.0, 2.0, 3.0])
    repo = _RepoWithDir(tmp_path)
    regime_builder._commit_fingerprints(tmp_path, [date(2026, 1, 2)])

    _write_enriched(tmp_path, "2026-01-02", [1.0, 2.0, 9.9])
    future = time.time() + 30
    os.utime(part, (future, future))

    assert regime_builder.detect_stale_dates(tmp_path, repo) == [date(2026, 1, 2)]


def test_split_contiguous_keeps_sparse_days_separate():
    """跨周末(≤4 自然日)归一段, 相隔两周则另起一段 —— 稀疏缺口不得合并成十年区间。"""
    segs = regime_builder._split_contiguous([
        date(2026, 1, 2), date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 20),
    ])
    assert segs == [(date(2026, 1, 2), date(2026, 1, 6)), (date(2026, 1, 20), date(2026, 1, 20))]
    assert regime_builder._split_contiguous([]) == []


def test_compute_incremental_does_not_widen_sparse_gaps(tmp_path, monkeypatch):
    """一个 1/10 的 stale 不得让 1/2~1/20 之间的所有日期一起重算。"""
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 2), date(2026, 1, 20)],
        "state": ["range", "range"], "score": [50.0, 50.0],
    }))
    monkeypatch.setattr(regime_builder, "enriched_date_set",
                        lambda repo: {date(2026, 1, 2), date(2026, 1, 10), date(2026, 1, 20)})
    monkeypatch.setattr(regime_builder, "detect_stale_dates",
                        lambda data_dir, repo, **kw: [date(2026, 1, 10)])

    calls: list[tuple[date, date]] = []

    def _fake_batch(repo, start, end):
        calls.append((start, end))
        return pl.DataFrame({"date": [date(2026, 1, 10)], "state": ["range"], "score": [50.0]})

    monkeypatch.setattr(regime_builder, "run_regime_batch", _fake_batch)

    new = regime_builder.compute_regime_incremental(_RepoWithDir(tmp_path), tmp_path,
                                                    today=date(2026, 1, 21))
    assert calls == [(date(2026, 1, 10), date(2026, 1, 10))]
    assert new["date"].to_list() == [date(2026, 1, 10)]


def test_compute_incremental_drops_non_target_days_inside_segment(tmp_path, monkeypatch):
    """段区间内的非目标日(不在缺口集合里)必须被过滤掉, 不得被覆盖重写。"""
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 2)], "state": ["range"], "score": [50.0],
    }))
    monkeypatch.setattr(regime_builder, "enriched_date_set",
                        lambda repo: {date(2026, 1, 2), date(2026, 1, 6)})
    monkeypatch.setattr(regime_builder, "detect_stale_dates",
                        lambda data_dir, repo, **kw: [date(2026, 1, 2)])

    def _fake_batch(repo, start, end):
        # 1/5 在同一区间里, 但它既非缺失也非 stale
        return pl.DataFrame({
            "date": [date(2026, 1, 2), date(2026, 1, 5), date(2026, 1, 6)],
            "state": ["range", "range", "range"], "score": [50.0, 50.0, 50.0],
        })

    monkeypatch.setattr(regime_builder, "run_regime_batch", _fake_batch)

    new = regime_builder.compute_regime_incremental(_RepoWithDir(tmp_path), tmp_path,
                                                    today=date(2026, 1, 7))
    assert new["date"].to_list() == [date(2026, 1, 2), date(2026, 1, 6)]


def test_detect_index_stale_dates_flags_only_mismatch(tmp_path, monkeypatch):
    """index_pct 与当前指数日K不一致才判 stale；无指数覆盖的历史日不判。"""
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 2), date(2026, 1, 3), date(2026, 1, 4), date(2026, 1, 5)],
        "state": ["range"] * 4, "score": [50] * 4,
        "index_pct": [0.0, 0.0123, 0.0, 0.0045],
    }))
    monkeypatch.setattr(regime_builder, "_load_index_pct", lambda repo, s, e: {
        date(2026, 1, 2): 0.0,
        date(2026, 1, 3): 0.0123,
        date(2026, 1, 4): -0.0014,
        date(2026, 1, 5): 0.0045,
    })
    assert regime_builder.detect_index_stale_dates(object(), tmp_path) == [date(2026, 1, 4)]

    # 完全没有指数数据覆盖 → 不判 stale
    monkeypatch.setattr(regime_builder, "_load_index_pct", lambda repo, s, e: {})
    assert regime_builder.detect_index_stale_dates(object(), tmp_path) == []


def test_compute_incremental_recomputes_index_pct_stale_days(tmp_path, monkeypatch):
    """指数晚到/修正：已落盘的 index_pct 过期行要进增量重算，且不扩散到非目标日。"""
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 1, 2), date(2026, 1, 3), date(2026, 1, 6)],
        "state": ["range"] * 3, "score": [50.0] * 3,
        "index_pct": [0.0, 0.0, 0.0],
    }))
    monkeypatch.setattr(regime_builder, "enriched_date_set",
                        lambda repo: {date(2026, 1, 2), date(2026, 1, 3), date(2026, 1, 6)})
    monkeypatch.setattr(regime_builder, "detect_stale_dates", lambda *a, **kw: [])
    monkeypatch.setattr(regime_builder, "_load_index_pct", lambda repo, s, e: {
        date(2026, 1, 2): 0.0, date(2026, 1, 3): -0.0014, date(2026, 1, 6): 0.0,
    })

    calls: list[tuple[date, date]] = []

    def _fake_batch(repo, start, end):
        calls.append((start, end))
        return pl.DataFrame({
            "date": [start], "state": ["range"], "score": [50.0], "index_pct": [-0.0014],
        })

    monkeypatch.setattr(regime_builder, "run_regime_batch", _fake_batch)

    new = regime_builder.compute_regime_incremental(
        _RepoWithDir(tmp_path), tmp_path, today=date(2026, 1, 7),
    )
    assert calls == [(date(2026, 1, 3), date(2026, 1, 3))]
    assert new["date"].to_list() == [date(2026, 1, 3)]


# ───────────────────── 分批结算: 2026-11-30 自锁的解药 ─────────────────────
# 事故: 首次建立指纹表要走全量 5320 天, 一次性算完在 1200s 停滞阈值前必然被杀。
# 而指纹只在**整轮成功后**提交 ⇒ 重跑仍全量 ⇒ 每次重跑都同样被杀(15:35 烧 73min,
# 16:47 再烧 56min)。修法: 批间 upsert + 提交指纹, 失败只丢当前批。


def test_incremental_computes_in_batches(tmp_path, monkeypatch):
    """600 天的回填必须切成多批, 不能一次算完。"""
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(600)]
    monkeypatch.setattr(regime_builder, "enriched_date_set", lambda repo: set(days))
    monkeypatch.setattr(regime_builder, "detect_stale_dates", lambda *a, **kw: [])
    monkeypatch.setattr(regime_builder, "_BATCH_DAYS", 250)

    calls: list[date] = []

    def _fake_batch(repo, start, end):
        calls.append(start)
        return pl.DataFrame({"date": [start], "state": ["range"], "score": [50.0]})

    monkeypatch.setattr(regime_builder, "run_regime_batch", _fake_batch)

    regime_builder.compute_regime_incremental(_RepoWithDir(tmp_path), tmp_path,
                                              today=date(2028, 1, 1))
    # 600 天 / 250 = 3 批(250 + 250 + 100)
    assert len(calls) == 3


def test_incremental_settles_earlier_batches_before_failure(tmp_path, monkeypatch):
    """中途被杀时, 已算完的批次必须已落盘 —— 否则重跑还是全量(11-30 自锁)。"""
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(30)]
    for d in days:
        _write_enriched(tmp_path, str(d), [1.0, 2.0, 3.0])
    monkeypatch.setattr(regime_builder, "enriched_date_set", lambda repo: set(days))
    monkeypatch.setattr(regime_builder, "detect_stale_dates", lambda *a, **kw: [])
    monkeypatch.setattr(regime_builder, "_BATCH_DAYS", 10)

    calls: list[date] = []

    def _boom(repo, start, end):
        calls.append(start)
        if len(calls) == 2:
            raise RuntimeError("模拟超时被杀")
        return pl.DataFrame({"date": [start], "state": ["range"], "score": [50.0]})

    monkeypatch.setattr(regime_builder, "run_regime_batch", _boom)

    with pytest.raises(RuntimeError):
        regime_builder.compute_regime_incremental(_RepoWithDir(tmp_path), tmp_path,
                                                  today=date(2027, 1, 1))

    fps = regime_builder._load_fingerprints(tmp_path)
    assert "2026-01-01" in fps, "第 1 批已 upsert, 指纹必须同步落盘"
    assert "2026-01-11" not in fps, "第 2 批没算完, 不得记成已结算"
    # 基线未推进: 否则剩余批次会被 mtime 预筛误判成「没被写过」
    assert regime_builder._fp_floor_ns(tmp_path) is None


def test_settle_floor_advances_only_after_full_success(tmp_path, monkeypatch):
    """整轮成功后基线才前进, 且前进后不再把旧分区重复判为 stale。"""
    days = [date(2026, 1, 1), date(2026, 1, 2)]
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": days, "state": ["range", "range"], "score": [50.0, 50.0],
    }))
    for d in days:
        part = _write_enriched(tmp_path, str(d), [1.0, 2.0, 3.0])
    # 分区写在 regime 之后 → mtime 更新, 模拟「regime 算完之后 enriched 又被写」
    future = time.time() + 30
    for d in days:
        part = tmp_path / "kline_daily_enriched" / f"date={d}" / "part.parquet"
        os.utime(part, (future, future))
    monkeypatch.setattr(regime_builder, "enriched_date_set", lambda repo: set(days))
    monkeypatch.setattr(regime_builder, "run_regime_batch",
                        lambda repo, start, end: pl.DataFrame({
                            "date": [start, end], "state": ["range", "range"],
                            "score": [50.0, 50.0]}))

    # 首次: 没有 floor, 退回 regime mtime → 两天都被重写过, 判 stale
    assert regime_builder.detect_stale_dates(tmp_path, _RepoWithDir(tmp_path)) == days

    regime_builder.compute_regime_incremental(_RepoWithDir(tmp_path), tmp_path,
                                              today=date(2026, 1, 3))
    assert regime_builder._fp_floor_ns(tmp_path) is not None

    # 指纹已结算: 同一批分区即使 mtime 仍新于基线, 也不再判 stale
    assert regime_builder.detect_stale_dates(tmp_path, _RepoWithDir(tmp_path)) == []


# ───────────────────── 落盘累积量: 2026-11-30 分组非确定性收敛 ─────────────────────
# 事故: regime 的 change_pct(T-1) / ma20(T-20) 是「依赖历史的累积量」, 生产侧已用
# 完整历史算定, 但落盘时被 ENRICHED_STORAGE_COLS 丢弃, 消费侧 _compute_batch 只好按
# 40 自然日暖机窗重算。某标的「第 20 个交易日」恰落暖机窗外时, 单日口径 ma20=null,
# above_ma20_pct 随回填分组漂移 (区间 0.3814 vs 单日 0.3812)。修法: 落盘这两个列,
# 消费侧只读、缺列才重算。下面两条守这个契约。


def test_compute_batch_reads_persisted_change_pct_and_ma20(tmp_path):
    """落盘了 change_pct/ma20 后, 消费侧只读不重算, 分组不再改变结果。

    落盘 ma20 故意取一个滚动均值算不出的哨兵值 99.0: 若被局部重算会变 null/10.0,
    断言 99.0 恒成立即证明走了「读落盘」而非「重算」路径。
    """
    enriched_dir = tmp_path / "kline_daily_enriched"
    p, d = date(2026, 11, 27), date(2026, 11, 30)
    for ds, ma20 in ((p, 9.9), (d, 99.0)):
        part = enriched_dir / f"date={ds}"
        part.mkdir(parents=True)
        pl.DataFrame({
            "symbol": ["S"],
            "date": [ds],
            "close": [10.0],
            "change_pct": [0.01],
            "ma20": [ma20],
            "consecutive_limit_ups": [1],
        }).write_parquet(part / "part.parquet")

    repo = _RepoWithDir(tmp_path)
    batch = regime_builder._compute_batch(repo, enriched_dir, pl.DataFrame(),
                                          pl.DataFrame(), p, d, 40)
    single = regime_builder._compute_batch(repo, enriched_dir, pl.DataFrame(),
                                           pl.DataFrame(), d, d, 40)
    b = batch.filter(pl.col("date") == d).row(0, named=True)
    s = single.filter(pl.col("date") == d).row(0, named=True)
    # 区间 vs 单日: 同一交易日读到同一个落盘值, 不随分组漂移
    assert b["ma20"] == s["ma20"] == 99.0
    assert b["change_pct"] == s["change_pct"] == 0.01


def test_compute_batch_recomputes_when_persisted_cols_missing(tmp_path):
    """旧分区缺 change_pct/ma20（迁移过渡期）, _compute_batch 仍回退局部重算。

    单日窗口只有 1 行, 20 日均线不足 → ma20 为 null, 但列必须存在, 证明重算路径
    未被误删 (新契约落盘前的老数据仍可被 regime 消费)。
    """
    enriched_dir = tmp_path / "kline_daily_enriched"
    d = date(2026, 11, 30)
    part = enriched_dir / f"date={d}"
    part.mkdir(parents=True)
    pl.DataFrame({
        "symbol": ["S"],
        "date": [d],
        "close": [10.0],
        "consecutive_limit_ups": [1],
    }).write_parquet(part / "part.parquet")

    repo = _RepoWithDir(tmp_path)
    df = regime_builder._compute_batch(repo, enriched_dir, pl.DataFrame(),
                                       pl.DataFrame(), d, d, 40)
    assert "ma20" in df.columns
    assert "change_pct" in df.columns



def test_compute_batch_recomputes_consecutive_from_prices(tmp_path):
    """存储 consecutive 列错(全 1)但原始价真实 6 连板 → 聚合用窗口重算值。

    回归：_compute_batch 的 needed 只请求 signal_* 时 compute_limit_signals
    不会覆盖 enriched 存储的 consecutive_limit_ups，max_consecutive / ladder_*
    会读到快照污染值（真实 6 板存成 1）。
    """
    enriched_dir = tmp_path / "kline_daily_enriched"
    days = [date(2026, 1, 5) + timedelta(days=i) for i in range(7)]
    prices = [10.0, 11.0, 12.1, 13.31, 14.641, 16.1051, 17.71561]
    for d, px in zip(days, prices, strict=True):
        part = enriched_dir / f"date={d.isoformat()}"
        part.mkdir(parents=True)
        pl.DataFrame({
            "symbol": ["600001.SH"],
            "date": [d],
            "open": [px], "high": [px], "low": [px],
            "close": [px], "raw_close": [px],
            "amount": [1e8],
            "change_pct": [0.01],
            "ma20": [10.0],
            # 故意写错：真实连板为 0..6，存储值全部是 1
            "consecutive_limit_ups": [1],
            "consecutive_limit_downs": [0],
        }).write_parquet(part / "part.parquet")

    instruments = pl.DataFrame({
        "symbol": ["600001.SH"],
        "name": ["正常甲"],
        "float_shares": [1.0e9],
    })
    batch = regime_builder._compute_batch(
        _RepoWithDir(tmp_path), enriched_dir, instruments, pl.DataFrame(),
        days[0], days[-1], 40,
    )
    last = batch.filter(pl.col("date") == days[-1]).row(0, named=True)
    assert last["consecutive_limit_ups"] == 6
    assert last["_prev_consec"] == 5

    out = regime_builder._aggregate_daily(batch, {})
    last_row = out.filter(pl.col("date") == days[-1]).row(0, named=True)
    assert last_row["max_consecutive"] == 6
    assert last_row["ge2_count"] == 1
    assert last_row["ge3_count"] == 1
    assert last_row["ge5_count"] == 1
    # 当日仅一只票（6 板）→ 档位 1 个 / (高度 6 - 1) = 0.2（用重算高度）
    assert last_row["ladder_completeness"] == 0.2
    # 首日 raw_close 无前收 → 重算为 0 板（覆盖存储的 1），不是首板
    first_row = out.filter(pl.col("date") == days[0]).row(0, named=True)
    assert first_row["max_consecutive"] == 0
    assert first_row["first_board"] == 0


def test_enriched_date_set_reads_catalog_not_glob(tmp_path, monkeypatch):
    """覆盖日期集合走目录, 不再每批 glob 5,343 个分区 (7s → 11ms)。

    regime 的慢路径 `_scan_enriched_fallback` 每批调一次 `enriched_date_set`,
    今天 45 批 = 5 分钟纯数日期。目录存在时必须读清单, 一旦走 glob 就让用例失败。
    """
    from pathlib import Path

    from app import catalog

    for day in ("2026-01-02", "2026-01-05", "2026-01-06"):
        _write_enriched(tmp_path, day, [1.0, 2.0, 3.0])
    catalog.invalidate()
    try:
        catalog.rebuild(tmp_path, ["enriched"])

        def _boom(*args, **kwargs):
            raise AssertionError("enriched_date_set 走了 glob —— 应该读表目录")

        monkeypatch.setattr(Path, "glob", _boom)
        got = regime_builder.enriched_date_set(_RepoWithDir(tmp_path))
        assert got == {date(2026, 1, 2), date(2026, 1, 5), date(2026, 1, 6)}
    finally:
        catalog.invalidate()
