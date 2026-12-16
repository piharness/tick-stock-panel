"""行业指数五态 → 分辨率标签 / 买点标的：纯函数与 industry_layer 的接线测试。

钉住三件事：
1. 五态只降级、不升级：只有「底部形成/下行 + 状态新鲜」是 A；状态陈旧、顶部形成、
   上行都不保留可执行判定；
2. 同格证据按 (state, fresh) 精确匹配，不借邻格；
3. 买点标的只输出代码/名称/现价/成交额，不输出股数/金额/限价。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ANALYSIS = REPO / "analysis"
if str(ANALYSIS) not in sys.path:
    sys.path.insert(0, str(ANALYSIS))

import etf_intraday as ei  # noqa: E402
import industry_lifecycle as il  # noqa: E402


def _state(state: str, *, fresh: bool, age: int = 12, available: bool = True) -> dict:
    return {
        "industry": "测试", "symbol": "000000.SH", "available": available,
        "state": state, "state_label": il.STATE_LABELS[state] if available else None,
        "age_days": age, "fresh": fresh, "since": "2026-12-01", "stale": not fresh,
    }


def test_resolve_is_downgrade_only():
    assert il.resolve(_state("bottom_forming", fresh=True))["tier"] == "A"
    assert il.resolve(_state("downtrend", fresh=True))["tier"] == "A"
    # 状态陈旧（含底部形成陈旧，历史同格 −753bp/胜率 9%）→ 降级
    assert il.resolve(_state("bottom_forming", fresh=False, age=60))["tier"] == "C"
    assert il.resolve(_state("downtrend", fresh=False, age=60))["tier"] == "C"
    # 顶部形成/上行：候选口径样本薄或方向冲突，不升级为可执行
    assert il.resolve(_state("top_forming", fresh=True))["tier"] == "B"
    assert il.resolve(_state("uptrend", fresh=True))["tier"] == "B"
    assert il.resolve({"available": False, "reason": "历史不足"})["tier"] == "—"


def test_resolve_respects_fresh_days_parameter():
    s = _state("bottom_forming", fresh=True, age=25)
    assert il.resolve(s, fresh_days=30)["tier"] == "A"
    assert il.resolve(s, fresh_days=20)["tier"] == "C"


def test_resolve_stale_label_is_read_as_range_but_reason_keeps_raw_state():
    s = _state("bottom_forming", fresh=True, age=12)
    s["stale"] = True
    s["state_label"] = "区间"  # 状态机对超期结构的改写
    r = il.resolve(s)
    assert r["tier"] == "C" and r["fresh"] is False
    assert "底部形成" in r["reason"] and "区间" in r["reason"]
    assert "状态持续 12 个交易日" in r["reason"]


def test_attach_targets_top2_above_f6_and_no_order_fields():
    layer = {"rows": [{"industry": "军工", "carrier": "OLD", "carrier_name": "旧载体", "close": None}]}
    pool = [
        {"symbol": "A", "name": "A军工", "industry": "军工", "close": 1.0, "amt_yi": 3.0},
        {"symbol": "B", "name": "B军工", "industry": "军工", "close": 2.0, "amt_yi": 1.0},
        {"symbol": "C", "name": "C军工", "industry": "军工", "close": 3.0, "amt_yi": 0.2},  # < 0.5 亿
        {"symbol": "D", "name": "D军工", "industry": "军工", "close": 4.0, "amt_yi": 5.0},
    ]
    ei.attach_targets(layer, pool)
    row = layer["rows"][0]
    assert [t["symbol"] for t in row["targets"]] == ["D", "A"]
    assert row["carrier"] == "D" and row["carrier_name"] == "D军工" and row["close"] == 4.0
    for t in row["targets"]:
        assert not ({"shares", "amount", "limit"} & set(t))


def test_pick_evidence_requires_same_state_and_freshness():
    ev = {
        "candidate": {"fwd20": [
            {"istate": "bottom_forming", "fresh": True, "n": 124},
            {"istate": "bottom_forming", "fresh": False, "n": 23},
        ]},
        "events": {"fwd20": [
            {"istate": "downtrend", "fresh": True, "n": 21},
        ]},
    }
    assert ei._pick_evidence(ev, "candidate", "bottom_forming", True)["n"] == 124
    assert ei._pick_evidence(ev, "candidate", "bottom_forming", False)["n"] == 23
    assert ei._pick_evidence(ev, "candidate", "downtrend", True) is None
    assert ei._pick_evidence(ev, "events", "downtrend", True)["n"] == 21
    assert ei._pick_evidence(None, "events", "downtrend", True) is None


def _watch(tmp_path: Path) -> None:
    p = tmp_path / "etf_watch"
    p.mkdir(parents=True, exist_ok=True)
    payload = {
        "meta": {"asof": "2026-12-16"},
        "new_events": [],
        "industries": [
            {"industry": "军工", "dd": -0.42, "vol_pct": 0.9, "amt20": 2e8,
             "best_symbol": "512710.SH", "best_name": "军工龙头ETF", "status": "CANDIDATE"},
            {"industry": "电新", "dd": -0.42, "vol_pct": 0.9, "amt20": 2e8,
             "best_symbol": "159755.SZ", "best_name": "电池ETF", "status": "CANDIDATE"},
            {"industry": "传媒", "dd": -0.42, "vol_pct": 0.9, "amt20": 2e8,
             "best_symbol": "159869.SZ", "best_name": "游戏ETF", "status": "CANDIDATE"},
        ],
    }
    (p / "latest.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_industry_layer_lifecycle_resolution_and_counts(tmp_path, monkeypatch):
    _watch(tmp_path)
    monkeypatch.setattr(ei, "DATA", tmp_path)
    monkeypatch.setattr(ei, "_trend_cycle", lambda: {
        "军工": {"symbol": "399368.SZ", "name": "军工", "years": 10, "trend_ann": 1.5,
                 "cyc": 16.3, "z": -1.2, "dd10": -45, "quad": "趋势↑·周期小"},
        "电新": {"symbol": "399417.SZ", "name": "电新", "years": 10, "trend_ann": 1.5,
                 "cyc": 16.3, "z": -1.2, "dd10": -45, "quad": "趋势↑·周期小"},
        "传媒": {"symbol": "399810.SZ", "name": "传媒", "years": 10, "trend_ann": 1.5,
                 "cyc": 16.3, "z": -1.2, "dd10": -45, "quad": "趋势↑·周期小"},
    })
    monkeypatch.setattr(il, "current_states", lambda _rep: {
        "军工": _state("bottom_forming", fresh=True, age=12),
        "电新": _state("downtrend", fresh=False, age=102),
        "传媒": _state("top_forming", fresh=True, age=5),
    })
    monkeypatch.setattr(ei, "_lifecycle_evidence", lambda: {
        "candidate": {"fwd20": [
            {"istate": "bottom_forming", "fresh": True, "n": 124, "industries": 8,
             "months": 11, "mean_bp": 650.6, "med_bp": 771.1, "win_pct": 74.2,
             "ci_lo": 30.3, "ci_hi": 979.0},
        ]},
        "events": {"fwd20": []},
    })

    layer = ei.industry_layer()
    by = {r["industry"]: r for r in layer["rows"]}

    assert by["军工"]["verdict"] == "核心" and by["军工"]["base_verdict"] == "核心"
    assert by["军工"]["resolution"] == "A"
    assert by["军工"]["state_evidence"]["n"] == 124

    assert by["电新"]["verdict"] == "观察" and by["电新"]["base_verdict"] == "核心"
    assert by["电新"]["resolution"] == "C"

    assert by["传媒"]["verdict"] == "观察" and by["传媒"]["base_verdict"] == "核心"
    assert by["传媒"]["resolution"] == "B"

    assert layer["counts"]["核心"] == 1
    assert layer["counts"]["观察"] == 2
    assert layer["resolution_counts"]["downgraded"] == 2
    assert layer["fresh_days"] == il.FRESH_DAYS
    # 规则里不再带仓位字段
    assert all("pos" not in r for r in layer["rules"])
    # 地图行带五态
    mp = {m["ind"]: m for m in layer["map"]}
    assert mp["军工"]["state"] == "bottom_forming"
    assert mp["军工"]["age_days"] == 12
