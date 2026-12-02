"""冲击账本（shock_ledger）的单测 —— 只测判定与结算口径，不碰真实分区。

四条不变量，缺一条账本就不可信：
  1. 冲击判定与 `shock_rules` 同一套阈值（改阈值必须换 RULES_VERSION）；
  2. T+3 判定只在数据够了之后才出结论，之前必须是 open（不能提前宣布）；
  3. sync 幂等：同一天重跑不新增事件；
  4. 已结算事件不再带 latest（否则「三天前判失败」会被读成「至今 +7.8%」）。
"""
from __future__ import annotations

import json
from datetime import date, timedelta

import polars as pl

from app.services import shock_ledger as sl
from app.services import shock_rules


def _hist(n: int = 80, spike_at: int = 40, spike: float = 0.07) -> pl.DataFrame:
    """造一段广度：默认在 index=40 处来一次 med_ret=7% 的冲击。

    n 必须 >= 61（_hs300 的下限）且 spike_at > 20（量比需要 20 日均值的 20 个前值）。
    """
    dates = [date(2026, 1, 5) + timedelta(days=i) for i in range(n)]
    med = [0.002] * n
    med[spike_at] = spike
    above = []
    for i in range(n):
        if i < spike_at:
            above.append(0.08 + 0.001 * i)
        elif i == spike_at:
            above.append(above[-1] + 0.20)
        else:
            above.append(above[-1] + 0.03)
    amt = [1.0e12] * n
    amt[spike_at] = 1.1e12
    return pl.DataFrame({
        "date": dates,
        "up_count": [4000] * n,
        "down_count": [1300] * n,
        "above_ma20_pct": above,
        "median_pct": med,
        "total_amount": amt,
        "limit_up": [50] * n,
        "first_board": [40] * n,
        "max_consecutive": [5] * n,
        "phase": ["repair"] * n,
        "state": ["weak"] * n,
    })


def _px(dates: list[date], base: float = 4000.0) -> pl.DataFrame:
    close = [base * (1 + 0.001 * i) for i in range(len(dates))]
    return pl.DataFrame({
        "symbol": ["000300.SH"] * len(dates),
        "date": dates,
        "open": close,
        "high": [c * 1.01 for c in close],
        "low": [c * 0.99 for c in close],
        "close": close,
    })


def test_detect_中位涨幅触发():
    h = shock_rules.detect(_hist())
    assert h["shock"].to_list().count(True) == 1
    i = h["shock"].to_list().index(True)
    assert h["regime"][i] == "washout"  # 前一日 above20 约 11.9%


def test_detect_量能不足不触发():
    h = _hist(spike=0.07)
    h = h.with_columns(pl.Series("total_amount", [1.0e12] * h.height))
    assert shock_rules.detect(h)["shock"].to_list().count(True) == 0


def test_regime_of_三档():
    assert shock_rules.regime_of(0.07) == "washout"
    assert shock_rules.regime_of(0.20) == "repair"
    assert shock_rules.regime_of(0.50) == "trend"


def test_confirm_need_下限():
    assert shock_rules.confirm_need(0.10) == 0.30
    assert round(shock_rules.confirm_need(0.40), 4) == 0.45


def test_settle_数据不足时不出结论():
    h = shock_rules.detect(_hist(n=43, spike_at=40))
    px = _px(h["date"].to_list())
    amount = {d.isoformat(): 1.0e12 for d in h["date"].to_list()}
    s = sl._settle(h, px, 40, amount)
    assert "t1" in s
    assert "t3" not in s  # 第 10+3 行不存在
    assert sl._verdict(s, 40, 42)[0] == "open"


def test_settle_三日确认与失败():
    h = shock_rules.detect(_hist())
    px = _px(h["date"].to_list())
    amount = {d.isoformat(): 1.0e12 for d in h["date"].to_list()}
    s = sl._settle(h, px, 40, amount)
    assert s["t3"]["confirmed"] is True
    assert sl._verdict(s, 40, 79)[0] == "confirmed"


def test_settle_价格不涨则失败():
    h = shock_rules.detect(_hist())
    dates = h["date"].to_list()
    px = _px(dates)
    # 把 T+3 收盘压到冲击日之下
    close = px["close"].to_list()
    close[43] = close[40] * 0.97
    px = px.with_columns(pl.Series("close", close))
    amount = {d.isoformat(): 1.0e12 for d in dates}
    s = sl._settle(h, px, 40, amount)
    assert s["t3"]["confirmed"] is False
    assert sl._verdict(s, 40, 79)[0] == "failed"


def test_sync_幂等(tmp_path):
    h = _hist()
    px = _px(h["date"].to_list())
    (tmp_path / "regime_history").mkdir()
    h.write_parquet(tmp_path / "regime_history" / "part.parquet")

    calls = {"n": 0}

    def fake_index_px(_data_dir):
        calls["n"] += 1
        return px

    sl.narrative_ledger._index_px = fake_index_px  # type: ignore[assignment]
    sl.narrative_ledger._recent_amount = lambda *a, **k: {}  # type: ignore[assignment]

    r1 = sl.sync(tmp_path)
    r2 = sl.sync(tmp_path)
    assert r1["added"] == 1
    assert r2["added"] == 0
    led = json.loads(sl.ledger_path(tmp_path).read_text(encoding="utf-8"))
    assert len(led["events"]) == 1
    assert led["events"][0]["rules_version"] == shock_rules.RULES_VERSION


def test_build_已结算事件不带_latest(tmp_path):
    h = shock_rules.detect(_hist())
    px = _px(h["date"].to_list())
    (tmp_path / "regime_history").mkdir()
    h.write_parquet(tmp_path / "regime_history" / "part.parquet")
    sl.narrative_ledger._index_px = lambda _d: px  # type: ignore[assignment]
    sl.narrative_ledger._recent_amount = lambda *a, **k: {}  # type: ignore[assignment]

    b = sl.build(tmp_path)
    assert b["ok"] is True
    ev = b["events"][0]
    assert ev["verdict"] == "confirmed"
    assert "latest" not in ev["settle"]
    assert b["scoreboard"]["n_confirmed"] == 1
    assert b["live_start"] == shock_rules.LEDGER_LIVE_START


def test_scoreboard_只统计前向台账不混历史回放():
    events = [
        {"date": "2005-06-24", "verdict": "confirmed", "settle": {"t20": {"ret_pct": 5.0}}},
        {"date": "2014-10-29", "verdict": "confirmed", "settle": {"t20": {"ret_pct": 4.0}}},
        {"date": "2025-06-24", "verdict": "confirmed", "settle": {"t20": {"ret_pct": 6.0}}},
        {"date": "2026-04-08", "verdict": "failed", "settle": {"t20": {"ret_pct": 2.0}}},
    ]
    sb = sl._scoreboard(events)
    assert sb["n_events"] == 2          # 只计 2025-05-07 起的实测
    assert sb["n_settled"] == 2
    assert sb["n_confirmed"] == 1
    assert sb["confirm_rate_pct"] == 50.0
    assert sb["confirmed_f20_median_pct"] == 6.0   # 只从实测组取，不含 2005/2014


def test_sync_历史回放段不进台账(tmp_path):
    """2005 年的冲击（< LEDGER_LIVE_START）不该被预登记进前向台账。"""
    n = 80
    spike_at = 40
    dates = [date(2005, 1, 5) + timedelta(days=i) for i in range(n)]
    med = [0.002] * n
    med[spike_at] = 0.07
    above = []
    for i in range(n):
        if i < spike_at:
            above.append(0.08 + 0.001 * i)
        elif i == spike_at:
            above.append(above[-1] + 0.20)
        else:
            above.append(above[-1] + 0.03)
    amt = [1.0e12] * n
    amt[spike_at] = 1.1e12
    h = shock_rules.detect(pl.DataFrame({
        "date": dates, "up_count": [4000] * n, "down_count": [1300] * n,
        "above_ma20_pct": above, "median_pct": med, "total_amount": amt,
        "limit_up": [50] * n, "first_board": [40] * n, "max_consecutive": [5] * n,
        "phase": ["repair"] * n, "state": ["weak"] * n,
    }))
    px = _px(h["date"].to_list())
    (tmp_path / "regime_history").mkdir()
    h.write_parquet(tmp_path / "regime_history" / "part.parquet")
    sl.narrative_ledger._index_px = lambda _d: px  # type: ignore[assignment]
    sl.narrative_ledger._recent_amount = lambda *a, **k: {}  # type: ignore[assignment]

    r = sl.sync(tmp_path)
    assert r["added"] == 0
    led = json.loads(sl.ledger_path(tmp_path).read_text(encoding="utf-8"))
    assert len(led["events"]) == 0


def test_sync_把历史回放迁到先验文件(tmp_path):
    """台账里若已有历史回放段（< live_start），sync 要把它挪到 prior.json、台账只留实测。"""
    h = shock_rules.detect(_hist())  # 2026 年，一次实测冲击
    px = _px(h["date"].to_list())
    (tmp_path / "regime_history").mkdir()
    h.write_parquet(tmp_path / "regime_history" / "part.parquet")
    sl.narrative_ledger._index_px = lambda _d: px  # type: ignore[assignment]
    sl.narrative_ledger._recent_amount = lambda *a, **k: {}  # type: ignore[assignment]

    # 预置一条 2005 年的历史事件进台账（模拟回填泄漏）
    (tmp_path / "shock_ledger").mkdir()
    prior_ev = {
        "date": "2005-06-24", "verdict": "confirmed", "verdict_at": "2005-06-27",
        "regime": "repair", "cap_pct": 40,
        "frozen": {"limit_up": 90, "first_board": 60, "first_board_share_pct": 66.7,
                   "above20_pct": 45.0, "max_consec": 4, "med_ret_pct": 4.5},
        "thresholds": {"above20_min_pct": 50.0, "price_above": 2400.0,
                       "amt_min_yi": 12000.0, "stop_below": 2350.0, "stop_pct": -2.0},
        "settle": {"t1": {"ret_pct": 0.5}, "t3": {"ret_pct": 2.0, "confirmed": True},
                   "t5": {"ret_pct": 3.0}, "t20": {"ret_pct": 8.0}},
        "settled_through": "2005-06-27",
    }
    sl._save(sl.ledger_path(tmp_path), {
        "version": 1, "rules_version": shock_rules.RULES_VERSION, "events": [prior_ev],
    })

    r = sl.sync(tmp_path)
    assert r["added"] == 1  # 只新增 2026 那笔实测

    led = json.loads(sl.ledger_path(tmp_path).read_text(encoding="utf-8"))
    assert len(led["events"]) == 1
    assert all(e["date"] >= shock_rules.LEDGER_LIVE_START for e in led["events"])

    prior = json.loads(sl.prior_path(tmp_path).read_text(encoding="utf-8"))
    assert [e["date"] for e in prior["events"]] == ["2005-06-24"]
