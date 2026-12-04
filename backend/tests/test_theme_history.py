"""题材历史：分段、分层、缓存、lookup 降级。

这些断言守的是「页面上的数字能追到唯一的算法」：
- 分段间隔与研究脚本一致（≤3 天算同一段）；
- 分层门槛与文档一致（≥10 常青 / 4–9 中期 / ≤3 事件）；
- 战场名不是首词 family 时，退到成员众数而不是显示空白；
- 缓存只在涨停池新增一天时失效。
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from app.services import limit_up_pool as pool
from app.services import theme_history as th

FAMILIES = {"算力": "算力", "算力租赁": "算力", "机器人": "机器人", "人形机器人": "机器人"}


def _row(symbol: str, reason: str) -> dict:
    return {
        "symbol": symbol, "name": symbol, "reason": reason, "first_seal": "09:35",
        "last_seal": "14:00", "opens": 0, "high_days": "首板", "boards": 1,
        "limit_type": "换手板", "seal_amount": 1e8, "turnover_rate": 10.0,
        "float_mcap": 1e10, "change_pct": 0.1, "suc_rate": 0.8,
    }


def _write(tmp_path: Path, day: date, symbols: list[tuple[str, str]]) -> None:
    pool.write_day(tmp_path, day, [_row(s, r) for s, r in symbols])


def test_tier_boundaries_match_doc():
    """分层门槛必须与 docs/theme-persistence.md 一致。"""
    assert th.tier_of(10) == "evergreen"
    assert th.tier_of(9) == "mid"
    assert th.tier_of(4) == "mid"
    assert th.tier_of(3) == "event"
    assert th.tier_of(1) == "event"
    assert th.TIER_EVERGREEN == 10
    assert th.TIER_MID == 4


def test_runs_merges_gaps_up_to_threshold():
    """间隔 ≤3 算同一段；>3 断段。"""
    assert th._runs([0, 1, 2], 3) == [(0, 2)]
    assert th._runs([0, 3], 3) == [(0, 3)]      # 间隔 3，同段
    assert th._runs([0, 4], 3) == [(0, 0), (4, 4)]  # 间隔 4，断段


def test_compute_counts_formed_days_and_segments(tmp_path: Path):
    """间隔按**交易日索引**算，不是自然日。

    所以测试必须真的写入「没有算力的交易日」（空表也算一天），否则
    `days_available` 会把 01-02 和 01-10 排成相邻两天，段就并起来了。
    """
    base = date(2024, 1, 2)
    two = [("000001.SZ", "算力+租赁"), ("000002.SZ", "算力租赁+云")]
    _write(tmp_path, base, two)                                  # idx 0
    _write(tmp_path, base + timedelta(days=1), two)              # idx 1
    _write(tmp_path, base + timedelta(days=2), [])               # idx 2 空
    _write(tmp_path, base + timedelta(days=3), two)              # idx 3（距 idx1 = 2，同段）
    for gap in range(4, 8):                                      # idx 4-7 空
        _write(tmp_path, base + timedelta(days=gap), [])
    _write(tmp_path, base + timedelta(days=8), two)              # idx 8（距 idx3 = 5，新段）
    # 机器人：只有 1 只的一天，不算成型
    _write(tmp_path, base + timedelta(days=2), [("000009.SZ", "人形机器人")])

    out = th.compute(tmp_path, FAMILIES)
    stats = out["stats"]
    assert "机器人" not in stats, "1 只不算成型"
    row = stats["算力"]
    assert row["formed_days"] == 4
    assert row["segments"] == 2
    assert row["max_run"] == 4          # idx 0,1,3 同段：跨度 4 天（只有 3 天成型）
    assert row["tier"] == "mid"         # 4 天 → 中期
    assert out["window_days"] == 9


def test_compute_empty_dir(tmp_path: Path):
    out = th.compute(tmp_path, FAMILIES)
    assert out["stats"] == {}
    assert out["window_days"] == 0
    assert out["as_of"] is None


def test_lookup_prefers_theme_then_falls_back_to_member_vote(tmp_path: Path):
    base = date(2024, 1, 2)
    _write(tmp_path, base, [("000001.SZ", "算力"), ("000002.SZ", "算力")])
    _write(tmp_path, base + timedelta(days=1), [("000001.SZ", "算力"), ("000003.SZ", "算力")])
    payload = th.compute(tmp_path, FAMILIES)

    # 1) 战场名就是 family：直接命中
    hit = th.lookup(payload, "算力", [{"token": "算力"}], FAMILIES)
    assert hit is not None
    assert hit["key"] == "算力"
    assert hit["formed_days"] == 2
    assert hit["tier"] == "event"        # 2 天 → 事件
    assert hit["next_day"] == th.NEXT_DAY_SURVIVAL["event"]

    # 2) 战场名是「共提及合并」出来的（不在 stats 里）：退到成员众数
    members = [{"token": "算力"}, {"token": "算力"}, {"token": "算力租赁"}]
    hit2 = th.lookup(payload, "华为昇腾", members, FAMILIES)
    assert hit2 is not None
    assert hit2["key"] == "算力"
    assert hit2["formed_days"] == 2

    # 3) 成员也没有可查的 family：返回 None，页面降级到「本轮第 N 天」
    assert th.lookup(payload, "陌生题材", [{"token": "陌生"}], FAMILIES) is None


def test_load_caches_and_invalidates_on_new_day(tmp_path: Path):
    base = date(2024, 1, 2)
    _write(tmp_path, base, [("000001.SZ", "算力"), ("000002.SZ", "算力")])

    first = th.load(tmp_path, FAMILIES)
    assert first["stats"]["算力"]["formed_days"] == 1
    cache = tmp_path / "user_data" / th.CACHE_NAME
    assert cache.exists()

    # 同一份数据再读：走缓存（内容一致）
    again = th.load(tmp_path, FAMILIES)
    assert again["stats"] == first["stats"]

    # 新增一天（目录 mtime 变）→ 重算
    import os
    import time

    _write(tmp_path, base + timedelta(days=1), [("000001.SZ", "算力"), ("000002.SZ", "算力")])
    os.utime(tmp_path / pool.POOL_DIR, (time.time() + 5, time.time() + 5))
    third = th.load(tmp_path, FAMILIES)
    assert third["stats"]["算力"]["formed_days"] == 2


def test_survival_constants_are_ordered():
    """常青 > 中期 > 事件 —— 如果这条不成立，页面上的百分比会自相矛盾。"""
    s = th.NEXT_DAY_SURVIVAL
    assert s["evergreen"] > s["mid"] > s["event"]
    assert s["all"] < s["evergreen"] and s["all"] > s["event"]
    i = th.IN_SAMPLE_SURVIVAL
    assert i["evergreen"] > i["mid"] > i["event"]


# ----------------------------------------------------------------------
# 三个「静默失效」的防线
# ----------------------------------------------------------------------
def test_window_is_capped_to_baseline(tmp_path: Path):
    """窗口必须硬截断在 253 天：分层门槛是绝对值，窗口一变全体漂移。

    Tushare 补进 2023-11 之后的 497 天后，若不做截断，「算力」的成型天数会从
    119 涨到 400 左右，几乎所有题材都越过 ≥10 天的常青门槛，而页面上的
    45.1% 还是 253 天算的 —— 数字与数据脱节且没有任何报错。
    """
    base = date(2024, 1, 1)
    total = th.HISTORY_WINDOW_DAYS + 20
    for i in range(total):
        _write(tmp_path, base + timedelta(days=i), [("000001.SZ", "算力"), ("000002.SZ", "算力")])

    out = th.compute(tmp_path, FAMILIES)
    assert out["window_days"] == th.HISTORY_WINDOW_DAYS
    assert out["survival_basis_days"] == th.HISTORY_WINDOW_DAYS
    # 只统计最后 253 天，所以 formed_days 不能超过窗口
    assert out["stats"]["算力"]["formed_days"] <= th.HISTORY_WINDOW_DAYS
    # 前 20 天被截掉：首个成型日不应是最早那天
    assert out["stats"]["算力"]["first_active"] > (base + timedelta(days=19)).isoformat()


def test_code_stamp_changes_with_caliber(monkeypatch):
    """改任何影响归属的常量，指纹都必须变，否则旧缓存会静默沿用。"""
    before = th._code_stamp()
    monkeypatch.setattr(th.rt, "THEME_ROOTS", frozenset({"算力", "光伏", "新增词根"}))
    assert th._code_stamp() != before


def test_cache_invalidates_when_code_changes(tmp_path: Path, monkeypatch):
    base = date(2024, 1, 2)
    _write(tmp_path, base, [("000001.SZ", "算力"), ("000002.SZ", "算力")])
    th.load(tmp_path, FAMILIES)
    cache = tmp_path / "user_data" / th.CACHE_NAME
    first = cache.read_text(encoding="utf-8")

    # 只改口径，不动数据
    monkeypatch.setattr(th, "SEGMENT_GAP", 1)
    th.load(tmp_path, FAMILIES)
    second = cache.read_text(encoding="utf-8")
    assert second != first, "改了口径但缓存没失效"


def test_empty_families_does_not_poison_cache(tmp_path: Path):
    """空映射是「不归并」模式（每个 token 自成一族），不是「无结果」。

    这种统计对页面是错的（`算力租赁` 和 `算力` 会被拆成两条），如果写进缓存，
    下一份真实语料会因指纹相同而永不重算。所以空映射只算不存。
    """
    base = date(2024, 1, 2)
    _write(tmp_path, base, [("000001.SZ", "算力"), ("000002.SZ", "算力")])
    out = th.load(tmp_path, {})
    assert out["stats"], "空映射仍会给出「不归并」的统计"
    assert not (tmp_path / "user_data" / th.CACHE_NAME).exists()

    # 之后用真实映射进来，必须能算出真结果（证明没被空缓存挡住）
    real = th.load(tmp_path, FAMILIES)
    assert real["stats"]["算力"]["formed_days"] == 1
