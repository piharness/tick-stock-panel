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


def _cur(state, now, *, toward=None, back=None, run_high=None):
    return {
        "state": state, "now_px": now, "toward_px": toward,
        "back_px": back, "run_high": run_high,
    }


def _price(cur, seg=None, theta_dn=0.25):
    return {x["id"]: x for x in ls._price_items(cur, seg, theta_dn)}


def test_bottom_forming_confirm_is_upward_not_hit():
    """底部形成时 toward_px 是上方的底确认线：现价在其下方不能算「已触发」。"""
    cur = _cur("bottom_forming", 6556.75, toward=7329.17, back=5863.34)
    by = _price(cur, {"base_px": 6572.73})
    confirm = by["confirm"]
    assert confirm["label"] == "底被确认"
    assert confirm["rule"] == "收盘站上确认线"
    assert confirm["target"] == 7329.17
    assert confirm["state"] != "hit"            # 修复前这里恒为 hit
    assert confirm["state"] == "watch"          # 6556.75 < 7329.17×0.95
    assert confirm["gap"] == pytest.approx(0.1178)
    # 底部假设作废看「跌破前低」，同样不能误报 hit
    assert by["reclaim"]["label"] == "底部假设作废"
    assert by["reclaim"]["target"] == 5863.34
    assert by["reclaim"]["state"] == "watch"

    # 逼近底确认线（上方 5% 内）是 near，不是 hit
    near = _price(_cur("bottom_forming", 7000.0, toward=7329.17, back=5863.34))
    assert near["confirm"]["state"] == "near"


def test_top_forming_and_uptrend_keep_original_rule():
    """顶部形成/上行的口径与方向保持不变。"""
    top = _price(
        _cur("top_forming", 750.0, toward=750.0, back=1000.0),
        {"base_px": 900.0},
    )
    assert top["confirm"]["label"] == "顶被确认"
    assert top["confirm"]["rule"] == "收盘跌破确认线"
    assert top["confirm"]["state"] == "hit"
    assert top["confirm"]["gap"] == pytest.approx(0.0)
    assert top["reclaim"]["target"] == pytest.approx(972.0)
    assert top["reclaim"]["state"] == "watch"

    top_near = _price(_cur("top_forming", 780.0, toward=750.0, back=1000.0))
    assert top_near["confirm"]["state"] == "near"

    up = _price(_cur("uptrend", 940.0, toward=900.0), None)
    assert up["confirm"]["label"] == "顶被确认"
    assert up["confirm"]["target"] == 900.0
    assert up["confirm"]["state"] == "near"     # 900×1.05 内
    assert up["reclaim"]["state"] == "unknown"  # 上行段没有 segment base_px


def test_downtrend_uses_restored_confirmation_line():
    """下行态顶已确认：不能拿 toward_px（进底部的反弹线）判 hit。"""
    by = _price(_cur("downtrend", 700.0, toward=660.0, run_high=1000.0))
    confirm = by["confirm"]
    assert confirm["target"] == pytest.approx(750.0)  # 1000×(1-0.25)
    assert confirm["state"] == "hit"
    assert confirm["label"] == "顶被确认"


def test_build_shape_on_real_data():
    if not (ROOT / "data" / "regime_history" / "part.parquet").exists():
        pytest.skip("本机没有行情数据")
    out = ls.build(ROOT / "data", "000001.SH", 0.25)
    assert len(out["items"]) == 5
    assert {x["id"] for x in out["items"]} == {"reclaim", "confirm", "tmt", "amount", "etf"}
    assert all(x["state"] in {"hit", "near", "watch", "unknown"} for x in out["items"])
    assert out["hit"] + out["unknown"] <= 5
    # 顶部假设下「作废线」永远在确认线之上：否则说明两处价位取反了
    # （底部形成时两条线换成底部口径，方向相反，见下方分支测试）。
    by_id = {x["id"]: x for x in out["items"]}
    if out["state"] in {"top_forming", "uptrend"}:
        assert by_id["reclaim"]["target"] > by_id["confirm"]["target"]


def test_build_hit_count_matches_items_and_bottom_confirm_not_hit():
    """页面直接读 hit/unknown 计数与 confirm.state；口径必须自洽。"""
    if not (ROOT / "data" / "regime_history" / "part.parquet").exists():
        pytest.skip("本机没有行情数据")
    ls._CACHE.clear()
    out = ls.build(ROOT / "data", "000905.SH", 0.25)
    assert out["hit"] == sum(1 for x in out["items"] if x["state"] == "hit")
    assert out["unknown"] == sum(1 for x in out["items"] if x["state"] == "unknown")
    assert out["state"] in {"uptrend", "top_forming", "downtrend", "bottom_forming", "range"}
    by_id = {x["id"]: x for x in out["items"]}
    confirm = by_id["confirm"]
    if out["state"] == "bottom_forming":
        assert confirm["state"] != "hit"
        assert confirm["value"] < confirm["target"]   # 现价在底确认线下方
        assert confirm["gap"] > 0
