"""叙事账本（narrative_ledger）的纯函数单测 —— 只测口径，不碰真实数据。

三件事必须成立，否则页面读数是错的：
  1. 上榜理由的分词把制度标签与题材标签分开（`融资融券`/`沪股通` 不进词频）；
  2. 分位函数对空列返回 None，不返回 0（0 会被页面读成「历史最低」）；
  3. `build` 在任何一块抛异常时仍返回其余块 —— 缺数要说缺，不能整页白屏。

真实数据的装配（读分区、拼指数、算概念涨幅）由分析脚本
`analysis/_diag_narrative_heat.py` 与容器内实测覆盖，不在单测里造 5,000 行假数据。
"""
from __future__ import annotations

from types import SimpleNamespace

import polars as pl
import pytest

from app.services import narrative_ledger as nl


def test_split_reason_拆开题材词与制度词():
    toks = nl._split_reason('机器人投资+厨房小家电+“羊”字辈')
    assert toks == ['机器人投资', '厨房小家电', '羊字辈']


def test_split_reason_去掉空段与括号():
    assert nl._split_reason('算力（租赁）、存储;高阶HDI') == ['算力', '租赁', '存储', '高阶HDI']


def test_split_reason_空串返回空列表():
    assert nl._split_reason('') == []


def test_pct_rank_空列返回_None():
    assert nl._pct_rank(pl.Series('x', [], dtype=pl.Float64), 1.0) is None


def test_pct_rank_全空列返回_None():
    assert nl._pct_rank(pl.Series('x', [None, None], dtype=pl.Float64), 1.0) is None


def test_pct_rank_极值():
    s = pl.Series('x', [1.0, 2.0, 3.0, 4.0])
    assert nl._pct_rank(s, 4.0) == 100.0
    assert nl._pct_rank(s, 0.5) == 0.0
    assert nl._pct_rank(s, 2.5) == 50.0


def test_build_单块失败不影响其余块(monkeypatch, tmp_path):
    """把四块里三块打瘸，`build` 仍要返回结构完整、失败块 ok=False 的 payload。"""
    monkeypatch.setattr(nl, "_temp", lambda _d: {"ok": True, "as_of": "2026-11-27"})
    monkeypatch.setattr(nl, "_structure", lambda _d: {"ok": True, "as_of": "2026-11-27", "state": "none"})
    monkeypatch.setattr(nl, "_mainline", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('boom')))
    monkeypatch.setattr(nl, "_flows", lambda _d: {"ok": True, "as_of": "2026-11-25"})
    monkeypatch.setattr(nl, "_index", lambda _d: {"ok": False, "error": 'no data'})
    monkeypatch.setattr(nl, "_words", lambda *_a, **_k: {"ok": True, "as_of": None, "rows": []})
    monkeypatch.setattr(nl, "_events", lambda _d: {"ok": True, "as_of": "2026-11-27", "next": {"n": 0}})

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=str(tmp_path)))
    out = nl.build(repo)

    assert out['as_of'] == '2026-11-27'
    assert out['blocks']['temp']['ok'] is True
    assert out['blocks']['structure']['ok'] is True
    assert out['blocks']['mainline']['ok'] is False
    assert 'boom' in out['blocks']['mainline']['error']
    assert out['blocks']['index']['ok'] is False
    assert out['blocks']['words']['ok'] is True
    assert out['blocks']['events']['ok'] is True
    assert 'disclaimer' in out


# ---------------------------------------------------------------- 结构状态

def _structure_fixture(*, shock_at: int = 79, rows: int = 80, px_after: float = 1.03,
                       above_after: float = 0.35, median_shock: float = 0.07):
    """合成 60+ 日 regime_history 与沪深300 序列，只测规则不测真实数据。"""
    import datetime as dt

    start = dt.date(2026, 1, 1)
    dates = [start + dt.timedelta(days=k) for k in range(rows)]
    above = [0.10] * rows
    median = [0.0] * rows
    amount = [100.0] * rows
    up = [2500] * rows
    down = [2500] * rows
    limit_up = [30] * rows
    above[shock_at] = 0.18
    median[shock_at] = median_shock
    amount[shock_at] = 130.0
    for k in range(shock_at + 1, min(shock_at + 4, rows)):
        amount[k] = 120.0
    up[shock_at] = 4000
    down[shock_at] = 500
    if shock_at + 3 < rows:
        above[shock_at + 3] = above_after
    hist = pl.DataFrame({
        "date": dates, "above_ma20_pct": above, "median_pct": median,
        "total_amount": amount, "up_count": up, "down_count": down,
        "limit_up": limit_up, "phase": ["repair"] * rows, "state": ["range"] * rows,
    })
    closes = [1.0 + 0.001 * k for k in range(rows)]
    if shock_at + 3 < rows:
        closes[shock_at + 3] = closes[shock_at] * px_after
    px = pl.DataFrame({
        "symbol": ["000300.SH"] * rows,
        "date": dates,
        "open": closes,
        "close": closes,
        "low": [c * 0.99 for c in closes],
    })
    return hist, px


def test_structure_点火未确认_洗盘档上限25():
    hist, px = _structure_fixture()
    out = nl._classify_structure(hist, px, {})
    assert out["ok"] is True
    assert out["state"] == "ignition"
    assert out["regime"] == "washout"
    assert out["position_cap_pct"] == 25
    assert out["confirm"]["trade_no"] == 3
    assert out["confirm"]["stop_pct"] < 0
    # 冲击腿 A 通过、B 不通过（+8pp < 15pp），量能与上涨占比通过
    tones = {e["key"]: e["tone"] for e in out["evidence"]}
    assert tones["shock_a"] == "ok"
    assert tones["shock_b"] == "muted"
    assert tones["amount"] == "ok"


def test_structure_三日确认_加至70():
    hist, px = _structure_fixture(shock_at=76, px_after=1.03, above_after=0.40)
    out = nl._classify_structure(hist, px, {})
    assert out["state"] == "confirmed"
    assert out["confirmed"] is True
    assert out["position_cap_pct"] == 70
    assert out["confirm_detail"]["ret3_pct"] > 0


def test_structure_三日失败_清仓():
    hist, px = _structure_fixture(shock_at=76, px_after=0.97, above_after=0.20)
    out = nl._classify_structure(hist, px, {})
    assert out["state"] == "failed"
    assert out["confirmed"] is False
    assert out["position_cap_pct"] == 0


def test_structure_无冲击_不硬造状态():
    hist, px = _structure_fixture(median_shock=0.01)
    out = nl._classify_structure(hist, px, {})
    assert out["state"] == "none"
    assert out["position_cap_pct"] == 0


def test_structure_确认后跌破广度_退出而不是继续70():
    """确认后第 4 日广度掉回 10% —— 页面必须归零，不能还挂 70% 上限。"""
    hist, px = _structure_fixture(shock_at=76, rows=85, px_after=1.03, above_after=0.40)
    out = nl._classify_structure(hist, px, {})
    assert out["state"] == "exited"
    assert out["confirmed"] is True
    assert out["active"] is False
    assert out["position_cap_pct"] == 0
    assert "35%" in (out["exit_reason"] or "")


# ---------------------------------------------------------------- 排除规则

def _lockup_frame() -> pl.DataFrame:
    """合成解禁表：带 d（YYYY-MM-DD）与 ratio_float（0-1）、lift_mcap_wan（万元）。"""
    return pl.DataFrame({
        "d": [
            "2026-11-20",  # 过去，不该进
            "2026-12-05",  # 未来 28 日内 · ≥10%
            "2026-12-10",  # 未来 28 日内 · ≥10%
            "2026-12-25",  # 未来 28 日内 · <10%
            "2027-01-20",  # 超出 28 日 · ≥10%
        ],
        "symbol": ["A", "B", "C", "D", "E"],
        "name": ["a", "b", "c", "d", "e"],
        "ratio_float": [0.20, 0.15, 0.30, 0.05, 0.40],
        "lift_mcap_wan": [10000, 20000, 30000, 40000, 50000],
    })


def test_excluded_lockups_只计未来28日内且达10pct阈值():
    out = nl._excluded_lockups(_lockup_frame(), "2026-11-27")
    # B(12-05, 0.15) 与 C(12-10, 0.30) 入选；A(过去) / D(<10%) / E(超窗) 排除
    assert out["n"] == 2
    assert out["horizon_days"] == nl.EXCLUDE_LOOKAHEAD_DAYS
    # 解禁市值 20000 + 30000 万元 = 5.0 亿
    assert out["mcap_yi"] == 5.0
    assert {r["symbol"] for r in out["rows"]} == {"B", "C"}
    # 按解禁市值降序：C(30000) 在前
    assert out["rows"][0]["symbol"] == "C"
    assert out["rows"][0]["ratio_pct"] == 30.0
    assert out["rows"][0]["mcap_yi"] == 3.0


def test_excluded_lockups_空表不崩():
    empty = _lockup_frame().filter(pl.col("ratio_float") > 999)
    out = nl._excluded_lockups(empty, "2026-11-27")
    assert out["n"] == 0
    assert out["rows"] == []


def test_temp_返回250日历史序列(tmp_path):
    """温度块要能画「今天在分布里的位置」，`_temp` 必须带 250 日历史序列。"""
    import datetime as dt

    n = 260
    dates = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(n)]
    h = pl.DataFrame({
        "date": dates,
        "limit_up": [50 + (i % 5) for i in range(n)],
        "total_amount": [1.0e12] * n,
        "above_ma20_pct": [0.3] * n,
        "seal_rate": [0.8] * n,
    })
    (tmp_path / "regime_history").mkdir()
    h.write_parquet(tmp_path / "regime_history" / "part.parquet")

    out = nl._temp(tmp_path)
    assert out["ok"] is True
    assert len(out["history"]) == 250
    assert out["history"][-1]["limit_up"] == 54
    assert out["history"][-1]["total_amount_yi"] == 10000.0  # 1e12 元 → 1e8 亿
    assert out["history"][-1]["above20_pct"] == 30.0
    assert out["history"][-1]["seal_rate_pct"] == 80.0
