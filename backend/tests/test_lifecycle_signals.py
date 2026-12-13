"""五条跟踪信号：口径、方向与缺数据时的降级。

这组测试盯两件事：
  1. `gap` 的方向必须统一成「正=还要涨、负=还要跌」，否则页面上一半信号的正负是反的；
  2. 数据缺了要 `unknown`，不能拿 0 冒充「已触发」——0 会被读成「条件成立」。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.services import lifecycle_signals as ls

ROOT = Path(__file__).resolve().parents[2]


def test_gap_is_target_over_value():
    assert ls._gap(100.0, 110.0) == pytest.approx(0.1)    # 还要涨 10%
    assert ls._gap(100.0, 90.0) == pytest.approx(-0.1)    # 还要跌 10%
    assert ls._gap(0.0, 10.0) is None                     # 除不了
    assert ls._gap(None, 10.0) is None


def test_state_uses_five_percent_band():
    # 向上触发：到 95% 的触发线才算「接近」
    assert ls._state(100.0, 110.0, lower_is_hit=False) == "watch"
    assert ls._state(107.0, 110.0, lower_is_hit=False) == "near"
    assert ls._state(110.0, 110.0, lower_is_hit=False) == "hit"
    # 向下触发：到 105% 的触发线才算「接近」
    assert ls._state(100.0, 90.0, lower_is_hit=True) == "watch"
    assert ls._state(93.0, 90.0, lower_is_hit=True) == "near"
    assert ls._state(90.0, 90.0, lower_is_hit=True) == "hit"
    assert ls._state(None, 90.0, lower_is_hit=True) == "unknown"


def test_build_shape_on_real_data():
    if not (ROOT / "data" / "regime_history" / "part.parquet").exists():
        pytest.skip("本机没有行情数据")
    out = ls.build(ROOT / "data", "000001.SH", 0.25)
    assert len(out["items"]) == 5
    assert {x["id"] for x in out["items"]} == {"reclaim", "confirm", "tmt", "amount", "etf"}
    assert all(x["state"] in {"hit", "near", "watch", "unknown"} for x in out["items"])
    assert out["hit"] + out["unknown"] <= 5
    # 顶部假设作废那条永远在确认线之上：否则说明两处价位取反了。
    by_id = {x["id"]: x for x in out["items"]}
    assert by_id["reclaim"]["target"] > by_id["confirm"]["target"]
