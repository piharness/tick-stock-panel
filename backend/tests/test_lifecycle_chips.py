"""筹码博弈层：口径、因果性与缺数据降级。

盯三件事：
  1. 参与度分档边界固定（页面文案与后端分档不能各说各的）；
  2. 滚动分位只用过去（未来数据不能改变今天的读数）；
  3. 缺数据时 available=False / 空字段，不拿 0 冒充「冰点」。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from app.services import lifecycle_chips as chips

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"


def test_phase_band_boundaries():
    assert chips.phase_of(None) == ("unknown", "数据不足")
    assert chips.phase_of(0.0) == ("ice", "冰点")
    assert chips.phase_of(0.199) == ("ice", "冰点")
    assert chips.phase_of(0.20) == ("cool", "冷清")
    assert chips.phase_of(0.40) == ("mid", "中性")
    assert chips.phase_of(0.60) == ("warm", "活跃")
    assert chips.phase_of(0.80) == ("hot", "过热")
    assert chips.phase_of(1.0) == ("hot", "过热")


def test_rank_corr_direction_and_small_n():
    up = chips._rank_corr([1.0, 2.0, 3.0, 4.0], [10.0, 20.0, 30.0, 40.0])
    assert up == {"n": 4, "rho": 1.0}
    down = chips._rank_corr([1.0, 2.0, 3.0, 4.0], [40.0, 30.0, 20.0, 10.0])
    assert down == {"n": 4, "rho": -1.0}
    assert chips._rank_corr([1.0, 2.0], [1.0, 2.0]) == {"n": 2, "rho": None}
    # None 成对剔除
    assert chips._rank_corr([1.0, None, 3.0], [2.0, 1.0, 4.0]) == {"n": 2, "rho": None}


def test_roll_rank_is_trailing_not_centered():
    x = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
    a = chips._roll_rank(x, window=3, min_obs=3)
    assert np.isnan(a[0]) and np.isnan(a[1])
    assert a[2] == 1.0          # [1,2,3] 中 3 最大
    assert a[3] == 1.0
    # 改未来（索引 4）不能改变索引 3 及之前的读数
    y = x.copy()
    y[4] = -100.0
    b = chips._roll_rank(y, window=3, min_obs=3)
    assert np.array_equal(a[:4], b[:4], equal_nan=True)


def test_findings_are_formatted_from_numbers():
    cal = {
        "bottoms": {"amount_pct": {
            "n": 2, "median": 0.3, "min": 0.1, "max": 0.5,
            "rows": [{"value": 0.1}, {"value": 0.5}],
        }},
        "tops": {"amount_pct": {
            "n": 1, "median": 1.0, "min": 1.0, "max": 1.0,
            "rows": [{"value": 1.0}],
        }},
        "clearance": {"half_life_vs_dn": {"n": 2, "rho": None}},
    }
    out = chips._findings(cal, [])
    assert any("2 个历史底里 1 个" in s for s in out)
    assert any("中位 30%" in s for s in out)
    assert any("1 个历史顶里 1 个" in s for s in out)


def test_missing_data_degrades_without_zeros(tmp_path):
    out = chips.build(tmp_path, "000001.SH", 0.25)
    assert out["available"] is False
    assert "reason" in out
    assert "now" not in out


@pytest.mark.skipif(not (DATA / "kline_daily_enriched").exists(), reason="本机没有全市场日线")
def test_real_build_contract():
    chips._CACHE.clear()
    chips._PANEL.clear()
    out = chips.build(DATA, "000001.SH", 0.25)
    assert out["available"] is True
    assert out["data_start"] <= "2005-01-04"[:10]
    now = out["now"]
    assert now["phase"] == chips.phase_of(now["amount_pct"])[0]
    assert 0.0 <= now["amount_pct"] <= 1.0
    assert now["amount_20d_yi"] and now["amount_20d_yi"] > 0
    assert now["shrink"] is not None and now["shrink"] > 0
    assert now["n_stocks"] > 1000
    assert len(out["bands"]) == 5
    assert len(out["history"]) >= 6
    # 每个历史轮次的筹码坐标：顶/底日期都在面板里，字段不越界
    for row in out["history"]:
        for key in ("high_chip", "low_chip", "bottom_chip"):
            chip = row.get(key)
            if chip is not None:
                if chip["amount_pct"] is not None:
                    assert 0.0 <= chip["amount_pct"] <= 1.0
                assert chip["shrink"] is None or chip["shrink"] > 0
    # 校准：底 >= 5 个（2005-07 无 3 年窗口，其余应有），顶 = 6 个
    cal = out["calibration"]
    assert cal["tops"]["amount_pct"]["n"] == 6
    assert cal["bottoms"]["amount_pct"]["n"] >= 5
    assert cal["bottoms"]["amount_pct"]["median"] is not None
    assert cal["clearance"]["n"] == 6
    # 验证：4 个事件族，三档 horizon + 基准齐全
    ids = {v["id"] for v in out["validation"]}
    assert ids == {"diliang", "diliang_shrink", "broker_turn", "broker_low_turn"}
    for v in out["validation"]:
        assert v["episodes"] >= 1
        assert set(v["horizons"]) == {"60", "120", "250"}
        assert set(v["base"]) == {"60", "120", "250"}
        assert v["dates"]
    assert out["findings"]
    assert out["caveats"]


@pytest.mark.skipif(not (DATA / "kline_daily_enriched").exists(), reason="本机没有全市场日线")
def test_cache_returns_same_payload_and_threshold_does_not_change_chip_now():
    chips._CACHE.clear()
    chips._PANEL.clear()
    a = chips.build(DATA, "000001.SH", 0.25)
    b = chips.build(DATA, "000001.SH", 0.25)
    assert a is b
    # 筹码读数本身与阈值无关；只有轮次划分（history / calibration）跟着阈值走
    c = chips.build(DATA, "000001.SH", 0.30)
    for key in ("amount_pct", "shrink", "turn_pct", "sec_rs20", "phase"):
        assert c["now"][key] == a["now"][key]
