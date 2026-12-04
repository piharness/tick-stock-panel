"""战场切分与角色分配 —— 纯函数为主，另加一条真实数据集成检查。

这一层要守住的不是「结果好看」，而是三条可加总的性质：
  1. 互斥：一只票只属于一个战场（否则「战场涨停数」会重复计数）；
  2. 闭口：`Σ战场 + 未归属 == 可炒涨停`（否则页面上的总数是错的）；
  3. 顺序可复述：每个角色都由一条单向规则选出，不涉及评分。
"""
from __future__ import annotations

from pathlib import Path

import polars as pl
import pytest

from app.services import shortline_field as sf


# ----------------------------------------------------------------------
# 概念窄化
# ----------------------------------------------------------------------
def _pairs(rows: list[tuple[str, str]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=["symbol", "concept"], orient="row")


def test_narrow_concepts_drops_by_size_and_blacklist():
    rows: list[tuple[str, str]] = []
    # 小概念（5 只）→ 保留
    rows += [(f"00000{i}.SZ", "小概念") for i in range(5)]
    # 宽基（500 只）→ 按上限剔除
    rows += [(f"10000{i}.SZ", "大宽基") for i in range(500)]
    # 成员数很小但在黑名单里 → 剔除
    rows += [(f"20000{i}.SZ", "预盈预增") for i in range(5)]
    out = sf.narrow_concepts(_pairs(rows))
    assert set(out["concept"].to_list()) == {"小概念"}


def test_narrow_concepts_keeps_boundary_members():
    rows = [(f"30000{i}.SZ", "边界概念") for i in range(sf.CONCEPT_MIN_MEMBERS)]
    out = sf.narrow_concepts(_pairs(rows))
    assert out.height == sf.CONCEPT_MIN_MEMBERS


def test_narrow_concepts_empty_is_safe():
    assert sf.narrow_concepts(_pairs([])).is_empty()


# ----------------------------------------------------------------------
# 贪心覆盖
# ----------------------------------------------------------------------
def test_greedy_cover_is_mutually_exclusive_and_counts_fresh():
    candidates = [
        {"concept": "A", "n": 3, "maxb": 2, "amt": 3.0},
        {"concept": "B", "n": 3, "maxb": 1, "amt": 2.0},   # 与 A 全重叠 → 0 新增
        {"concept": "C", "n": 2, "maxb": 1, "amt": 1.0},   # 1 只新增 → 不够 2，跳过
        {"concept": "D", "n": 2, "maxb": 1, "amt": 1.0},   # 2 只全新 → 成为战场
    ]
    syms = {
        "A": ["s1", "s2", "s3"],
        "B": ["s1", "s2", "s3"],
        "C": ["s1", "s4"],
        "D": ["s5", "s6"],
    }
    out = sf.greedy_cover(candidates, syms)
    assert [b["concept"] for b in out] == ["A", "D"]
    assert out[0]["n_fresh"] == 3 and out[1]["n_fresh"] == 2
    seen = [s for b in out for s in b["stocks"]]
    assert len(seen) == len(set(seen)), "同一只票不得出现在两个战场"


def test_greedy_cover_respects_limit():
    candidates = [
        {"concept": f"C{i}", "n": 2, "maxb": 1, "amt": 1.0} for i in range(5)
    ]
    syms = {f"C{i}": [f"s{i}a", f"s{i}b"] for i in range(5)}
    out = sf.greedy_cover(candidates, syms, limit=2)
    assert len(out) == 2


def test_greedy_cover_skips_single_stock_leftovers():
    candidates = [
        {"concept": "A", "n": 2, "maxb": 1, "amt": 1.0},
        {"concept": "B", "n": 2, "maxb": 1, "amt": 1.0},
    ]
    syms = {"A": ["s1", "s2"], "B": ["s1", "s3"]}
    out = sf.greedy_cover(candidates, syms)
    assert [b["concept"] for b in out] == ["A"]


# ----------------------------------------------------------------------
# 角色
# ----------------------------------------------------------------------
def _stock(symbol: str, boards: int, amount: float, first_seal: str | None) -> dict:
    return {"symbol": symbol, "name": symbol, "boards": boards,
            "amount": amount, "first_seal": first_seal}


def test_roles_are_exclusive_and_ordered():
    stocks = [
        _stock("low", 1, 5e8, "10:30"),
        _stock("leader", 3, 2e8, "13:00"),
        _stock("early", 1, 1e8, "09:31"),
        _stock("late", 2, 3e8, None),
    ]
    leader, vanguard, rear = sf.assign_roles(stocks)
    assert leader["symbol"] == "leader"          # 板数优先于成交额
    assert vanguard["symbol"] == "early"         # 剩余里首封最早
    assert [s["symbol"] for s in rear] == ["late", "low"]  # 板数→成交额
    ids = [leader["symbol"], vanguard["symbol"], *[s["symbol"] for s in rear]]
    assert len(ids) == len(set(ids)) == len(stocks)


def test_roles_tiebreak_by_amount():
    stocks = [_stock("a", 2, 1e8, "10:00"), _stock("b", 2, 9e8, "10:00")]
    leader, _, _ = sf.assign_roles(stocks)
    assert leader["symbol"] == "b"


def test_roles_missing_seal_sorts_last():
    stocks = [_stock("a", 1, 1e8, None), _stock("b", 1, 1e8, "14:50")]
    _, vanguard, _ = sf.assign_roles(stocks)
    assert vanguard["symbol"] == "b"


def test_roles_cap_rear_only_for_pathological_concepts():
    """正常战场（≤20 只）后排必须全列，用户要看具体标的；只有病态概念才折叠。"""
    normal = [_stock(f"n{i}", 1, 1e8 - i, "10:00") for i in range(20)]
    assert len(sf.assign_roles(normal)[2]) == 18

    huge = [_stock(f"h{i}", 1, 1e9 - i, "10:00") for i in range(60)]
    leader, vanguard, rear = sf.assign_roles(huge)
    assert len(rear) == sf.MAX_REAR
    assert len({leader["symbol"], vanguard["symbol"]} | {s["symbol"] for s in rear}) == 2 + sf.MAX_REAR


def test_roles_empty():
    assert sf.assign_roles([]) == (None, None, [])


# ----------------------------------------------------------------------
# 中军
# ----------------------------------------------------------------------
def test_pick_mid_uses_amount_not_mcap():
    members = [
        {"symbol": "giant", "amount": 2e7, "mcap": 5e11},   # 大市值但没成交
        {"symbol": "active", "amount": 9e8, "mcap": 5e10},
    ]
    assert sf.pick_mid(members)["symbol"] == "active"


def test_pick_mid_none_below_threshold():
    members = [{"symbol": "thin", "amount": 1e6, "mcap": 1e10}]
    assert sf.pick_mid(members) is None


# ----------------------------------------------------------------------
# 龙虎榜读取：日期不得越过 as_of
# ----------------------------------------------------------------------
def test_load_lhb_never_reads_future(tmp_path: Path):
    import json
    from datetime import date

    base = tmp_path / "dragon_tiger"
    base.mkdir()
    payload = {"all": {"stock_items": [{"thscode": "000001.SZ", "limit_reason": "x"}]},
               "hot_money": {"hot_money_items": []}}
    for d in ("2026-12-01", "2026-12-03"):
        (base / f"date={d}.json").write_text(json.dumps(payload), encoding="utf-8")
    got = sf.load_lhb(tmp_path, date(2026, 12, 2))
    assert got["trade_date"] == date(2026, 12, 1)


def test_load_lhb_missing_dir_is_safe(tmp_path: Path):
    from datetime import date

    got = sf.load_lhb(tmp_path, date(2026, 12, 3))
    assert got["trade_date"] is None and got["reasons"] == {}


# ----------------------------------------------------------------------
# 空数据降级
# ----------------------------------------------------------------------
def test_build_empty_dir_degrades(tmp_path: Path):
    out = sf.build(tmp_path)
    assert out["state"] == "no_kline"
    assert out["battlefields"] == []
    assert out["summary"]["limit_up"] == 0


# ----------------------------------------------------------------------
# 真实数据集成：闭口 + 互斥
# ----------------------------------------------------------------------
_DATA = Path(__file__).resolve().parents[2] / "data"


@pytest.mark.skipif(not (_DATA / "kline_daily_enriched").exists(), reason="无本地数据")
def test_real_data_closure_and_exclusivity():
    out = sf.build(_DATA)
    if out["state"] != "ok":
        pytest.skip("当日无可用行情")
    s = out["summary"]
    seen: list[str] = []
    for b in out["battlefields"]:
        stocks = [b["leader"], b["vanguard"], *b["rear"]]
        syms = [x["symbol"] for x in stocks if x]
        # 角色覆盖战场内全部涨停（后排被截断时按 rear_more 计数）
        assert len(syms) + b["rear_more"] == b["n_limit_up"], b["name"]
        assert len(syms) == len(set(syms)), f"{b['name']} 内角色重复"
        seen.extend(b["symbols"])
    assert len(seen) == len(set(seen)), "同一只票出现在两个战场"
    assert len(seen) + s["unassigned"] == s["eligible"], "战场未闭口"
    assert s["max_boards"] >= 1
