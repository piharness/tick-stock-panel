"""连板数单一事实源：存储列错误时，共享重算 / 梯队 / 看板都必须给真实连板。

审计 2026-12-15 P1 §3.1 #3：shortline_field 已经用最近 12 个 enriched 分区重算
连板数，但 limit-ladder 与 market_overview_builder 仍读
`consecutive_limit_ups` 存储列（快照路径写入的分区会丢前一日状态，6 板可能存成
1 板）。这里构造「存储列全错（当日全 1、前日全 0）但原始价是真 6 连板」的
合成分区，验证共享重算与两个消费方的口径。
"""
from __future__ import annotations

import os
from datetime import date, timedelta
from types import SimpleNamespace

import polars as pl
import pytest

from app.api import screener as screener_api
from app.services import limit_state
from app.services import market_overview_builder as mob
from app.services import preferences
from app.services.screener import ScreenerService
from tests.signal_seeds import install_pipeline_caches

# 7 个交易日：前 1 日为基准，后 6 日 600000.SH 连续涨停 → as_of 真 6 板。
_DAYS = [
    date(2026, 9, 7),
    date(2026, 9, 8),
    date(2026, 9, 9),
    date(2026, 9, 10),
    date(2026, 9, 11),
    date(2026, 9, 14),
    date(2026, 9, 15),
]
_AS_OF = _DAYS[-1]
_PREV = _DAYS[-2]
_DAY_BEFORE_PREV = _DAYS[-3]
_FUTURE = date(2026, 9, 16)

_PRICES: dict[str, list[float]] = {
    # 10.00 → 11.00 → 12.10 → 13.31 → 14.64 → 16.10 → 17.71：第 2~7 日连续 6 个涨停
    "600000.SH": [10.00, 11.00, 12.10, 13.31, 14.64, 16.10, 17.71],
    # 第 5、6 日涨停（2 板），第 7 日未涨停也未摸板 → 断板(prev 2 板)
    "600001.SH": [10.00, 10.00, 10.00, 10.00, 11.00, 12.10, 12.70],
    # 第 6、7 日跌停（2 连跌）
    "000001.SZ": [10.00, 10.00, 10.00, 10.00, 10.00, 9.00, 8.10],
}
_SYMBOLS = list(_PRICES)
_NAMES = {"600000.SH": "甲", "600001.SH": "乙", "000001.SZ": "丙"}


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    install_pipeline_caches(monkeypatch)
    limit_state.clear_cache()
    yield
    limit_state.clear_cache()


def _enriched_base(root):
    return root / "kline_daily_enriched"


def _write_day(root, day, prices, *, stored_up: int = 0, stored_down: int = 0) -> None:
    part = _enriched_base(root) / f"date={day.isoformat()}"
    part.mkdir(parents=True, exist_ok=True)
    syms = list(prices)
    vals = [float(prices[s]) for s in syms]
    pl.DataFrame({
        "symbol": syms,
        "date": [day] * len(syms),
        "open": vals,
        "high": vals,
        "low": vals,
        "close": vals,
        "volume": [1_000_000.0] * len(syms),
        "amount": [1e8, 2e8, 3e8][: len(syms)],
        "raw_close": vals,
        "raw_high": vals,
        "raw_low": vals,
        "turnover_rate": [5.0] * len(syms),
        # 存储列故意错误（快照路径丢前日状态）：当日全 1、之前日全 0。
        "consecutive_limit_ups": [stored_up] * len(syms),
        "consecutive_limit_downs": [stored_down] * len(syms),
    }).write_parquet(part / "part.parquet")


def _write_instruments(root) -> None:
    inst_dir = root / "instruments"
    inst_dir.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "symbol": _SYMBOLS,
        "name": [_NAMES[s] for s in _SYMBOLS],
        "float_shares": [1e9] * len(_SYMBOLS),
        "listing_date": [date(2020, 1, 1)] * len(_SYMBOLS),
    }).write_parquet(inst_dir / "instruments.parquet")


def _write_fixture(root) -> None:
    for i, day in enumerate(_DAYS):
        prices = {s: _PRICES[s][i] for s in _SYMBOLS}
        stored = 1 if day == _AS_OF else 0
        _write_day(root, day, prices, stored_up=stored, stored_down=stored)
    _write_instruments(root)


def _snapshot_df() -> pl.DataFrame:
    """当日 enriched 快照：存储列全是错的 1，信号列是当日真实涨跌停状态。"""
    closes = [_PRICES[s][-1] for s in _SYMBOLS]
    return pl.DataFrame({
        "symbol": _SYMBOLS,
        "name": [_NAMES[s] for s in _SYMBOLS],
        "open": closes,
        "high": closes,
        "low": closes,
        "close": closes,
        "change_pct": [0.10, 0.05, -0.10],
        "amount": [1e8, 2e8, 3e8],
        "turnover_rate": [5.0] * 3,
        "volume": [1_000_000.0] * 3,
        "vol_ratio_5d": [1.0] * 3,
        "consecutive_limit_ups": [1, 1, 1],
        "consecutive_limit_downs": [1, 1, 1],
        "signal_limit_up": [True, False, False],
        "signal_broken_limit_up": [False, False, False],
        "signal_limit_down": [False, False, True],
        "signal_limit_down_recovery": [False, False, False],
        "ma5": [10.0] * 3,
        "ma20": [9.0] * 3,
        "ma60": [8.0] * 3,
        "high_60d": [20.0] * 3,
        "low_60d": [5.0] * 3,
        "signal_n_day_high": [False] * 3,
        "signal_n_day_low": [False] * 3,
    })


class _NoDepth:
    def get_sealed_map(self, _as_of, is_down: bool = False) -> dict:
        return {}

    def is_sealed_ready(self, _as_of) -> bool:
        return False

    def get_sealed_age(self, _as_of):
        return None


class _Repo:
    def __init__(self, data_dir):
        self.store = SimpleNamespace(data_dir=data_dir)

    def execute_all(self, _sql, _params):
        return []


def _ladder(monkeypatch, tmp_path, direction: str = "up"):
    df = _snapshot_df()
    monkeypatch.setattr(ScreenerService, "_load_enriched_for_date", lambda self, d: df)
    repo = _Repo(tmp_path)
    state = SimpleNamespace(repo=repo, depth_service=_NoDepth())
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    return screener_api.limit_ladder(
        request, as_of=_AS_OF, direction=direction, ext_columns=None,
    )


def _overview(monkeypatch, tmp_path, depth_service=None):
    df = _snapshot_df()
    monkeypatch.setattr(ScreenerService, "_load_enriched_for_date", lambda self, d: df)
    monkeypatch.setattr(preferences, "get_emotion_score_config", lambda: None)
    return mob.build_market_overview(
        _Repo(tmp_path), depth_service=depth_service, as_of=_AS_OF,
    )


# ----------------------------------------------------------------------
# 共享重算
# ----------------------------------------------------------------------
def test_shared_recompute_ignores_wrong_stored_columns(tmp_path):
    _write_fixture(tmp_path)

    state = limit_state.get_limit_state(tmp_path, _AS_OF)

    assert state.as_of == _AS_OF
    assert state.prev_as_of == _PREV
    assert state.up["600000.SH"] == 6
    assert state.prev_up["600000.SH"] == 5
    assert state.up["600001.SH"] == 0
    assert state.prev_up["600001.SH"] == 2
    assert state.down["000001.SZ"] == 2
    assert state.prev_down["000001.SZ"] == 1
    assert "600000.SH" in state.signal_limit_up
    assert "000001.SZ" in state.signal_limit_down

    # 窗口窄表：真实 6 板，不依赖存储列
    win = limit_state.recompute_window(tmp_path, as_of=_AS_OF)
    day = win.filter(pl.col("date") == _AS_OF).to_dicts()
    by_sym = {r["symbol"]: r for r in day}
    assert by_sym["600000.SH"]["boards"] == 6
    assert by_sym["000001.SZ"]["boards_down"] == 2


def test_shortline_recompute_limit_state_reuses_shared_impl(tmp_path):
    from app.services import shortline_field as sf

    _write_fixture(tmp_path)
    inst = sf._instruments(tmp_path)
    out = sf._recompute_limit_state(tmp_path, _DAYS[-2:], inst)

    assert set(out.columns) == {
        "date", "symbol", "boards", "signal_limit_up", "signal_broken_limit_up",
        "limit_up_price", "amount", "change_pct", "turnover_rate", "raw_close",
    }
    row = out.filter(
        (pl.col("symbol") == "600000.SH") & (pl.col("date") == _AS_OF)
    ).to_dicts()[0]
    assert row["boards"] == 6
    assert row["signal_limit_up"] is True


def test_historical_as_of_uses_window_up_to_as_of_not_future(tmp_path):
    _write_fixture(tmp_path)
    # 追加未来分区：全都不涨停/不跌停，且存储列仍为 0
    _write_day(
        tmp_path, _FUTURE,
        {"600000.SH": 10.00, "600001.SH": 10.00, "000001.SZ": 10.00},
    )

    state = limit_state.get_limit_state(tmp_path, _AS_OF)
    assert state.as_of == _AS_OF
    assert state.up["600000.SH"] == 6

    hist = limit_state.get_limit_state(tmp_path, _PREV)
    assert hist.as_of == _PREV
    assert hist.prev_as_of == _DAY_BEFORE_PREV
    assert hist.up["600000.SH"] == 5
    assert hist.prev_up["600000.SH"] == 4
    assert hist.up["600001.SH"] == 2
    assert hist.down["000001.SZ"] == 1


def test_cache_hit_and_invalidation_on_partition_change(tmp_path, monkeypatch):
    _write_fixture(tmp_path)
    calls = {"n": 0}
    orig = limit_state._compute_window

    def _counting(*args, **kwargs):
        calls["n"] += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(limit_state, "_compute_window", _counting)

    first = limit_state.get_limit_state(tmp_path, _AS_OF)
    assert first.up["600000.SH"] == 6
    second = limit_state.get_limit_state(tmp_path, _AS_OF)
    assert second == first
    assert calls["n"] == 1, "相同数据第二次调用应命中缓存"

    # 改写当日分区（600000 收盘不再涨停）→ 文件 stat 变化必须让缓存失效
    path = _enriched_base(tmp_path) / f"date={_AS_OF.isoformat()}" / "part.parquet"
    st = path.stat()
    _write_day(
        tmp_path, _AS_OF,
        {"600000.SH": 16.50, "600001.SH": 12.70, "000001.SZ": 8.10},
        stored_up=1, stored_down=1,
    )
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

    third = limit_state.get_limit_state(tmp_path, _AS_OF)
    assert calls["n"] == 2
    assert third.up["600000.SH"] == 0
    assert third.prev_up["600000.SH"] == 5


def test_cache_invalidates_on_instruments_change(tmp_path, monkeypatch):
    _write_fixture(tmp_path)
    calls = {"n": 0}
    orig = limit_state._compute_window

    def _counting(*args, **kwargs):
        calls["n"] += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(limit_state, "_compute_window", _counting)

    limit_state.get_limit_state(tmp_path, _AS_OF)
    assert calls["n"] == 1

    inst_path = tmp_path / "instruments" / "instruments.parquet"
    st = inst_path.stat()
    os.utime(inst_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    limit_state.get_limit_state(tmp_path, _AS_OF)
    assert calls["n"] == 2


def test_shared_no_data_and_missing_partition_are_safe(tmp_path):
    empty = limit_state.get_limit_state(tmp_path, _AS_OF)
    assert empty.as_of is None
    assert empty.up == {} and empty.down == {}
    assert limit_state.recompute_window(tmp_path, as_of=_AS_OF).is_empty()

    # 分区目录存在但 part.parquet 缺失
    part = _enriched_base(tmp_path) / f"date={_AS_OF.isoformat()}"
    part.mkdir(parents=True)
    missing = limit_state.get_limit_state(tmp_path, _AS_OF)
    assert missing.as_of is None
    assert missing.up == {}


# ----------------------------------------------------------------------
# limit-ladder 接线
# ----------------------------------------------------------------------
def test_limit_ladder_uses_recomputed_boards_and_prev(tmp_path, monkeypatch):
    _write_fixture(tmp_path)

    up = _ladder(monkeypatch, tmp_path, "up")
    stocks = {s["symbol"]: s for t in up["tiers"] for s in t["stocks"]}
    assert stocks["600000.SH"]["boards"] == 6
    assert stocks["600000.SH"]["status"] == "limit_up"
    assert stocks["600000.SH"]["consecutive_limit_ups"] == 6
    # 600001 当日未涨停但前一日重算为 2 板 → 断板 boards = prev + 1 = 3
    assert stocks["600001.SH"]["boards"] == 3
    assert stocks["600001.SH"]["status"] == "failed"
    assert {t["boards"]: t["count"] for t in up["tiers"]} == {6: 1, 3: 1}
    assert up["counts"] == {"up": 1, "down": 1}

    down = _ladder(monkeypatch, tmp_path, "down")
    down_stocks = {s["symbol"]: s for t in down["tiers"] for s in t["stocks"]}
    assert down_stocks["000001.SZ"]["boards"] == 2
    assert down_stocks["000001.SZ"]["status"] == "limit_down"
    assert down_stocks["000001.SZ"]["consecutive_limit_downs"] == 2
    assert {t["boards"]: t["count"] for t in down["tiers"]} == {2: 1}
    assert down["counts"] == {"up": 1, "down": 1}


def test_limit_ladder_falls_back_without_recompute_data(tmp_path, monkeypatch):
    payload = _ladder(monkeypatch, tmp_path, "up")
    # 空目录 → 回退存储列：600000 存储 1 板（信号涨停），不抛异常
    stocks = {s["symbol"]: s for t in payload["tiers"] for s in t["stocks"]}
    assert stocks["600000.SH"]["boards"] == 1
    assert payload["counts"] == {"up": 1, "down": 1}


# ----------------------------------------------------------------------
# market_overview_builder 接线 + 与梯队计数一致
# ----------------------------------------------------------------------
def test_overview_uses_recomputed_boards_and_matches_ladder_counts(tmp_path, monkeypatch):
    _write_fixture(tmp_path)

    out = _overview(monkeypatch, tmp_path)
    limit = out["limit"]
    # 600000 重算为 6 板；600001 存储列虽是 1，但重算为 0 板且无涨停信号 → 不计入
    assert limit["limit_up"] == 1
    assert limit["limit_down"] == 1
    assert limit["max_boards"] == 6
    assert len(limit["tiers"]) == 1
    assert limit["tiers"][0]["boards"] == 6
    assert limit["tiers"][0]["count"] == 1
    assert limit["tiers"][0]["stocks"][0]["symbol"] == "600000.SH"
    assert sum(t["count"] for t in limit["tiers"] if t["boards"] >= 2) == 1

    ladder = _ladder(monkeypatch, tmp_path, "up")
    assert ladder["counts"]["up"] == limit["limit_up"]
    assert ladder["counts"]["down"] == limit["limit_down"]


def test_overview_fallback_without_recompute_data(tmp_path, monkeypatch):
    out = _overview(monkeypatch, tmp_path)
    limit = out["limit"]
    # 空目录 → 保留存储列旧口径，不抛异常（3 只存储 ups 均为 1）
    assert limit["limit_up"] == 3
    assert limit["max_boards"] == 1
    assert limit["tiers"][0]["boards"] == 1
    assert limit["tiers"][0]["count"] == 3


# ----------------------------------------------------------------------
# 自适应窗口：长连板 / 长停复牌（固定 12 日窗口会数错）
# ----------------------------------------------------------------------
def _write_instruments_for(root, symbols: list[str]) -> None:
    inst_dir = root / "instruments"
    inst_dir.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "symbol": symbols,
        "name": [f"票{i}" for i in range(len(symbols))],
        "float_shares": [1e9] * len(symbols),
        "listing_date": [date(2020, 1, 1)] * len(symbols),
    }).write_parquet(inst_dir / "instruments.parquet")


def _limit_up_cents(cents: int) -> int:
    """与 price_limits.polars_limit_price 同一整数分算法（±10%，半分进位）。"""
    return (cents * 110 + 50) // 100


def test_long_streak_beyond_default_window_is_not_truncated(tmp_path, monkeypatch):
    """14 连板 > WINDOW_DAYS(12)：自适应扩窗必须给真实 14 板，而不是截成 12。"""
    total = 15  # 1 个基准日(10.00) + 14 个涨停
    days = [date(2026, 9, 1) + timedelta(days=i) for i in range(total)]
    prices = [10.00]
    cents = 1000
    for _ in range(total - 1):
        cents = _limit_up_cents(cents)
        prices.append(cents / 100.0)
    for i, day in enumerate(days):
        _write_day(
            tmp_path, day, {"600000.SH": prices[i]},
            stored_up=1 if i == total - 1 else 0,
        )
    _write_instruments_for(tmp_path, ["600000.SH"])
    calls = {"n": 0}
    orig = limit_state._compute_window

    def _counting(*args, **kwargs):
        calls["n"] += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(limit_state, "_compute_window", _counting)

    last, prev = days[-1], days[-2]
    state = limit_state.get_limit_state(tmp_path, last)
    assert state.as_of == last and state.prev_as_of == prev
    assert state.up["600000.SH"] == 14
    assert state.prev_up["600000.SH"] == 13
    first_calls = calls["n"]
    assert first_calls >= 2, "自适应扩窗应实际重算过短窗口"
    # 缓存命中后第二次调用结果不变，且不再从 12 日重复重算短窗
    assert limit_state.get_limit_state(tmp_path, last) == state
    assert calls["n"] == first_calls

    win = limit_state.recompute_window(tmp_path, as_of=last)
    row = win.filter(
        (pl.col("symbol") == "600000.SH") & (pl.col("date") == last)
    ).to_dicts()[0]
    assert row["boards"] == 14

    rng = limit_state.recompute_boards_range(tmp_path, last, last)
    got = rng.filter(pl.col("symbol") == "600000.SH")["boards"].to_list()
    assert got == [14]


def test_suspension_resume_keeps_previous_close_and_streak(tmp_path):
    """停牌 20 个交易日后复牌，复牌首日/次日涨停 → 2 板（窗口必须包含停牌前收盘）。"""
    days = [date(2026, 9, 1) + timedelta(days=i) for i in range(23)]
    for i, day in enumerate(days):
        row = {"600000.SH": 10.00}
        if i == 0:
            row["600002.SH"] = 10.00
        elif i == 21:
            row["600002.SH"] = 11.00   # 较停牌前 10.00 涨停
        elif i == 22:
            row["600002.SH"] = 12.10   # 再涨停 → 2 板
        _write_day(tmp_path, day, row)
    _write_instruments_for(tmp_path, ["600000.SH", "600002.SH"])

    last = days[-1]
    state = limit_state.get_limit_state(tmp_path, last)
    assert state.up["600002.SH"] == 2
    assert state.prev_up["600002.SH"] == 1

    rng = limit_state.recompute_boards_range(tmp_path, last, last)
    got = rng.filter(pl.col("symbol") == "600002.SH")["boards"].to_list()
    assert got == [2]


def test_overview_fake_up_exclusion_still_applies_after_recompute(tmp_path, monkeypatch):
    _write_fixture(tmp_path)

    class _Depth:
        def get_sealed_map(self, _as_of, is_down: bool = False) -> dict:
            if is_down:
                return {}
            return {"600000.SH": {"sealed": False, "vol": 0, "ready": True, "age": None}}

        def is_sealed_ready(self, _as_of) -> bool:
            return True

    out = _overview(monkeypatch, tmp_path, depth_service=_Depth())
    limit = out["limit"]
    assert limit["sealed_ready"] is True
    assert limit["fake_up"] == 1
    assert limit["limit_up"] == 0
    assert limit["max_boards"] == 0
    assert limit["tiers"] == []
