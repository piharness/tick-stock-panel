"""宽度快照的纯函数口径。SQL 走真实数据，不在这里测；这里只锁住三档边界与板块归类。"""
from __future__ import annotations

from app.services import market_breadth as mb


def test_summary_boundaries():
    # > −10% 是「仍在高位」；≤ −25% 是「已确认熊」；中间归 middle。
    dds = [-0.05, -0.10, -0.249, -0.25, -0.60]
    s = mb._summary(dds)
    assert s["n"] == 5
    assert s["median_dd"] == -0.249
    assert s["share_above_10"] == 1 / 5    # 只有 -0.05
    assert s["share_mid"] == 2 / 5         # -0.10、-0.249
    assert s["share_below_25"] == 2 / 5    # -0.25、-0.60
    assert abs(s["share_above_10"] + s["share_mid"] + s["share_below_25"] - 1.0) < 1e-9


def test_board_routing():
    assert mb._board("300750.SZ") == "创业板"
    assert mb._board("301236.SZ") == "创业板"
    assert mb._board("688981.SH") == "科创"
    assert mb._board("830799.BJ") == "北交所"
    assert mb._board("600519.SH") == "主板"
    assert mb._board("000001.SZ") == "主板"


def test_snapshot_returns_none_on_empty_dir(tmp_path):
    assert mb.snapshot(tmp_path) is None
