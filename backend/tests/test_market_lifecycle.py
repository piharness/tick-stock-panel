"""生命周期域：轮回切分、当前定位、数据缺失边界。

不依赖真实行情：用合成价格构造可控的 L→H→L，让「切分是否正确」可以被断言，
而不是拿历史数据碰运气。真实数据的回归由 API 冒烟覆盖。
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import numpy as np
import polars as pl

from app.services import market_lifecycle as ml


def _frame(prices: list[float]) -> pl.DataFrame:
    d0 = date(2020, 1, 1)
    return pl.DataFrame({
        "date": [d0 + timedelta(days=i) for i in range(len(prices))],
        "close": prices,
    })


def _cycle_prices() -> list[float]:
    """100 横盘 → 150 天涨到 200（约 4.9 个月）→ 80 天跌到 120 → 走平。

    点数按自然日堆，所以「一个月」≈ 30 个点；上涨段必须超过 4 个月，
    否则 full_bull 判不出来（那是被测的门槛，不是构造失误）。
    """
    return (
        [100.0] * 10
        + list(np.linspace(100, 200, 150))
        + list(np.linspace(200, 120, 80))
        + [120.0] * 20
    )


def test_zigzag_cuts_one_complete_cycle():
    lc = ml.Lifecycle("TEST", _frame(_cycle_prices()), 0.25)
    assert len(lc.cycles) == 1
    c = lc.cycles[0]
    assert c.full_bull is True
    assert abs(c.up_ret - 1.0) < 0.02
    assert abs(c.dn_ret + 0.40) < 0.02
    assert c.up_speed > 0


def test_pullback_under_10pct_stays_uptrend():
    # 只跌 6%：既没到 10% 的形成带，也没到 25% 的顶确认 → 仍在上行
    prices = [100.0] * 10 + list(np.linspace(100, 200, 150)) + list(np.linspace(200, 188, 12))
    lc = ml.Lifecycle("TEST", _frame(prices), 0.25)
    cur = lc.current()
    assert cur is not None
    assert cur["state"] == "uptrend" and cur["state_label"] == "上行"
    assert cur["high_px"] > cur["now_px"]
    assert cur["drawdown"] < 0
    assert cur["back_px"] is None


def test_bounce_over_10pct_is_bottom_forming_not_a_new_cycle():
    # 跌 45% 后反弹 13.6%：底未确认（25%），只能算「底部形成」，不是新周期
    prices = [100.0] * 10 + list(np.linspace(100, 200, 150)) + list(np.linspace(200, 110, 90)) + list(np.linspace(110, 125, 15))
    lc = ml.Lifecycle("TEST", _frame(prices), 0.25)
    cur = lc.current()
    assert cur is not None
    assert cur["state"] == "bottom_forming" and cur["state_label"] == "底部形成"
    assert cur["high"] is not None and cur["drawdown"] < -0.3
    assert cur["bounce"] is not None and cur["bounce"] > 0.1
    assert cur["back_px"] is not None and cur["toward_px"] > cur["now_px"]


def test_threshold_changes_cycle_count_not_direction():
    prices = _cycle_prices()
    wide = ml.Lifecycle("TEST", _frame(prices), 0.30)
    tight = ml.Lifecycle("TEST", _frame(prices), 0.20)
    # 幅度 100%/40% 在三档阈值下都是同一轮：轮回数相同
    assert len(wide.cycles) == len(tight.cycles) == 1


def test_build_reports_missing_data_instead_of_empty_cycle_list(tmp_path: Path):
    payload = ml.build(tmp_path, symbol="000001.SH")
    assert payload["available"] is False
    assert "index_history" in payload["reason"]


def test_build_reads_parquet_and_returns_current(tmp_path: Path):
    target = tmp_path / "index_history"
    target.mkdir(parents=True)
    # build() 要求 >=500 行（真实指数起码 500 个交易日），所以这里给足长度。
    # 两轮：完整一轮 100→200→120，第二轮 120→190 后回撤 2.6%（未确认反转）。
    prices = (
        [100.0] * 10
        + list(np.linspace(100, 200, 400))
        + list(np.linspace(200, 120, 150))
        + list(np.linspace(120, 190, 250))
        + list(np.linspace(190, 185, 60))
    )
    pl.DataFrame({
        "date": [date(2015, 1, 1) + timedelta(days=i) for i in range(len(prices))],
        "close": prices,
    }).write_parquet(target / "000001.SH.parquet")

    ml._CACHE.clear()
    payload = ml.build(tmp_path, symbol="000001.SH", peer="000905.SH")
    assert payload["available"] is True
    assert payload["current"]["state"] == "uptrend"
    assert payload["peer"] is None
    assert payload["cycles"][0]["full_bull"] is True


def test_volume_ratios_use_same_cycle_only():
    """量能只用同轮内比值：上行段 / 前 60 日、下行段 / 上行段。

    绝对成交量跨年不可比（1996 年上证日成交 1.3 亿、2026 年 500 亿），
    所以这两个比值是唯一能放进台账的量能口径。
    """
    prices = (
        [100.0] * 60
        + list(np.linspace(100, 90, 20))
        + list(np.linspace(90, 180, 150))
        + list(np.linspace(180, 130, 40))   # 跌 27.8% → 触发反转，形成完整一轮
    )
    vols = [100.0] * 80 + [300.0] * 150 + [150.0] * 40
    lc = ml.Lifecycle(
        "TEST",
        pl.DataFrame({
            "date": [date(2015, 1, 1) + timedelta(days=i) for i in range(len(prices))],
            "close": prices,
            "volume": vols,
        }),
        0.25,
    )
    assert len(lc.cycles) == 1
    c = lc.cycles[0]
    assert c.vol_expand is not None and abs(c.vol_expand - 3.0) < 0.05
    assert c.vol_contract is not None and abs(c.vol_contract - 0.5) < 0.05


def test_current_volume_uses_same_contract_as_history():
    """当前「缩量比」必须与历史 Cycle.vol_contract 同口径（下行段均量 / 上行段均量），
    否则拿「近 20 日」去比「整段下行」会得出相反的结论。"""
    prices = (
        [100.0] * 60
        + list(np.linspace(100, 90, 20))
        + list(np.linspace(90, 180, 150))
        + list(np.linspace(180, 150, 30))   # 只跌 16.7%，未确认反转
    )
    vols = [100.0] * 80 + [300.0] * 150 + [150.0] * 30
    lc = ml.Lifecycle(
        "TEST",
        pl.DataFrame({
            "date": [date(2015, 1, 1) + timedelta(days=i) for i in range(len(prices))],
            "close": prices,
            "volume": vols,
        }),
        0.25,
    )
    cur = lc.current()
    assert cur["state"] == "top_forming"
    assert cur["vol_vs_up"] is not None and abs(cur["vol_vs_up"] - 0.5) < 0.05
    assert cur["vol_vs_base"] is not None and abs(cur["vol_vs_base"] - 1.5) < 0.05
