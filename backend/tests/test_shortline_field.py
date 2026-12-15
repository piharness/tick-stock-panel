"""战场构建 —— 计数口径与角色规则。

这一层要守住的不是「结果好看」，而是三条可加总的性质：
  1. 闭口：`Σ 战场成员 + 孤证 + 无原因 == 可炒涨停`；
  2. 互斥：一只票只属于一个战场，且角色（龙头/先锋/后排）也互斥；
  3. 计数只认原因：战场里的每只票都必须有涨停原因原话，概念不参与计数。
"""
from __future__ import annotations

from pathlib import Path

import polars as pl
import pytest

from app.services import shortline_field as sf


# ----------------------------------------------------------------------
# 概念窄化（只用于别名与「疑似扩散」）
# ----------------------------------------------------------------------
def _pairs(rows: list[tuple[str, str]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=["symbol", "concept"], orient="row")


def test_narrow_concepts_drops_by_size_and_blacklist():
    rows: list[tuple[str, str]] = []
    rows += [(f"00000{i}.SZ", "小概念") for i in range(5)]
    rows += [(f"10000{i}.SZ", "大宽基") for i in range(500)]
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


def test_roles_list_all_rear_without_cap():
    """用户要「看具体标的」：2–20 只的战场必须全列，不截断。"""
    stocks = [_stock(f"s{i}", 1, 1e8 - i, "10:00") for i in range(20)]
    leader, vanguard, rear = sf.assign_roles(stocks)
    assert len(rear) == 18
    assert len({leader["symbol"], vanguard["symbol"]} | {s["symbol"] for s in rear}) == 20


def test_roles_empty():
    assert sf.assign_roles([]) == (None, None, [])


# ----------------------------------------------------------------------
# 中军
# ----------------------------------------------------------------------
def test_pick_mid_uses_amount_not_mcap():
    members = [
        {"symbol": "giant", "amount": 2e7, "mcap": 5e11},
        {"symbol": "active", "amount": 9e8, "mcap": 5e10},
    ]
    assert sf.pick_mid(members)["symbol"] == "active"


def test_pick_mid_none_below_threshold():
    members = [{"symbol": "thin", "amount": 1e6, "mcap": 1e10}]
    assert sf.pick_mid(members) is None


# ----------------------------------------------------------------------
# 龙虎榜：日期不得越过 as_of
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


def test_reason_corpus_empty_dir(tmp_path: Path):
    assert sf.reason_corpus(tmp_path) == {}


# ----------------------------------------------------------------------
# 空数据降级
# ----------------------------------------------------------------------
def test_build_empty_dir_degrades(tmp_path: Path):
    out = sf.build(tmp_path)
    assert out["state"] == "no_kline"
    assert out["battlefields"] == []
    assert out["summary"]["limit_up"] == 0


# ----------------------------------------------------------------------
# 真实数据集成：闭口 + 互斥 + 只认原因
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
        assert b["n_limit_up"] == len(b["members"])
        assert b["n_limit_up"] >= sf.MIN_THEME_MEMBERS
        for m in b["members"]:
            assert m["reason"], f"{b['name']} 的成员必须带涨停原因"
            assert m["role"] in ("leader", "vanguard", "rear")
        roles = [m["symbol"] for m in b["members"]]
        assert len(roles) == len(set(roles)), f"{b['name']} 内成员重复"
        seen.extend(roles)
    assert len(seen) == len(set(seen)), "同一只票出现在两个战场"
    assert (
        len(seen) + len(out["singletons"]) + len(out["unlabeled"]) == s["eligible"]
    ), "战场未闭口"
    assert s["theme_stocks"] == len(seen)
    assert s["reason_stocks"] == s["theme_stocks"] + s["singleton_stocks"]
    assert s["max_boards"] >= 1
    # 同一份数据两次构建必须逐字节一致：概念投票的平票顺序曾让「疑似扩散」
    # 在两次构建之间从 16 变成 17。
    assert sf.build(_DATA) == out


# ----------------------------------------------------------------------
# 五档 sealed：假涨停从涨停计数/可炒池/最高连板统一剔除
# ----------------------------------------------------------------------
def _stub_build(monkeypatch, day):
    """固定一天 hist：1 只 5 板假涨停 + 3 只真涨停(3/2/1 板) + 1 只炸板。"""
    hist = pl.DataFrame({
        "date": [day] * 5,
        "symbol": ["603370.SH", "600001.SH", "000001.SZ", "300001.SZ", "600002.SH"],
        "boards": [5, 3, 2, 1, 0],
        "signal_limit_up": [True, True, True, True, False],
        "signal_broken_limit_up": [False, False, False, False, True],
        "amount": [1e8, 2e8, 3e8, 4e8, 5e7],
        "change_pct": [0.10, 0.10, 0.10, 0.10, 0.05],
        "turnover_rate": [5.0, 5.0, 5.0, 5.0, 5.0],
        "raw_close": [11.0, 12.0, 13.0, 14.0, 10.0],
    })
    monkeypatch.setattr(sf, "_recompute_limit_state", lambda dd, days, inst: hist)
    monkeypatch.setattr(sf, "load_lhb", lambda dd, d: {"trade_date": None, "reasons": {}, "seats": {}})
    monkeypatch.setattr(sf.limit_up_pool, "load_day", lambda dd, d: {})
    monkeypatch.setattr(sf.theme_history, "load", lambda dd, fam: {})


def _make_day_dir(tmp_path: Path, day) -> None:
    part = tmp_path / "kline_daily_enriched" / f"date={day.isoformat()}"
    part.mkdir(parents=True, exist_ok=True)


def test_build_excludes_fake_limit_up_from_injected_sealed(tmp_path: Path, monkeypatch):
    from datetime import date

    day = date(2026, 12, 15)
    _make_day_dir(tmp_path, day)
    _stub_build(monkeypatch, day)

    out = sf.build(tmp_path, sealed_up={"603370.SH": False, "600001.SH": True})
    s = out["summary"]

    assert s["sealed_ready"] is True
    assert s["fake_up"] == 1
    assert s["limit_up"] == 3           # 原始 4 只涨停 - 1 只假涨停
    assert s["eligible"] == 3
    assert s["max_boards"] == 3         # 5 板假涨停被剔除
    assert s["ge2"] == 2
    assert s["broken"] == 1
    assert s["seal_rate"] == 75.0       # 3 / (3 + 1)
    # 闭口仍成立，且假涨停不在未归因名单里
    assert len(out["unlabeled"]) == s["eligible"]
    assert "603370.SH" not in {u["symbol"] for u in out["unlabeled"]}
    assert "sealed_correction" in out["caliber"]


def test_build_reads_persisted_depth5_when_not_injected(tmp_path: Path, monkeypatch):
    from datetime import date

    day = date(2026, 12, 15)
    _make_day_dir(tmp_path, day)
    _stub_build(monkeypatch, day)
    depth_dir = tmp_path / "depth5" / f"date={day.isoformat()}"
    depth_dir.mkdir(parents=True)
    pl.DataFrame({
        "symbol": ["603370.SH", "600001.SH"],
        "sealed_up": [False, True],
    }).write_parquet(depth_dir / "part.parquet")

    out = sf.build(tmp_path)
    s = out["summary"]

    assert s["sealed_ready"] is True
    assert s["fake_up"] == 1
    assert s["limit_up"] == 3
    assert s["max_boards"] == 3


def test_build_without_sealed_data_keeps_raw_caliber(tmp_path: Path, monkeypatch):
    from datetime import date

    day = date(2026, 12, 15)
    _make_day_dir(tmp_path, day)
    _stub_build(monkeypatch, day)

    out = sf.build(tmp_path)
    s = out["summary"]

    assert s["sealed_ready"] is False
    assert s["fake_up"] == 0
    assert s["limit_up"] == 4
    assert s["eligible"] == 4
    assert s["max_boards"] == 5
    assert len(out["unlabeled"]) == 4
