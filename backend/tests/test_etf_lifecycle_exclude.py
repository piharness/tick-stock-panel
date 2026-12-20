"""ETF 生命周期口径的「只保留股票型」：现金/商品不能漏进五态分布。

2026-12-18 的 329 只里，159005 快钱ETF汇添富是唯一的「区间」；另有 3 只
金 ETF（159830/159831/159834）混在「下行」里。原因是 EXCLUDE 写了
「快线/添益/黄金/白银」，却漏了「快钱」「金ETF」「上海金」。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis.etf_lifecycle import EXCLUDE  # noqa: E402


def test_cash_and_gold_etfs_are_excluded() -> None:
    for name in (
        "快钱ETF汇添富",
        "金ETF天弘",
        "金ETF嘉实",
        "上海金ETF",
        "黄金ETF华安",
        "银行ETF",
        "红利ETF",
        "货币ETF易方达",
        "中证500低波动ETF华安",
        "高股息ETF",
        "证券ETF国泰",
        "券商ETF华宝",
        "证券保险ETF易方达",
        "证券指数ETF",
        "证券先锋ETF华富",
        "上证券商ETF汇安",
    ):
        assert re.search(EXCLUDE, name), name


def test_equity_etfs_are_not_excluded() -> None:
    for name in (
        "创业板ETF易方达",
        "沪深300ETF华泰柏瑞",
        "科创50ETF",
        "半导体ETF华夏",
        "储能电池ETF易方达",
        # 价值/质量里也有高波动品种，不按名称一刀切，交给 60 日波动率过滤
        "创业板价值ETF华夏",
        "500质量成长ETF",
        # 管理人叫「中银证券」不是证券行业 ETF；裸「证券」关键词会误杀
        "创业板ETF中银证券",
        "中证500ETF中银证券",
    ):
        assert not re.search(EXCLUDE, name), name
