"""挂单成交结算（settle_fills）的判据与资金流。

钉四件事：
1. 开盘 ≤ 限价 → 按开盘价成交，回写 positions（entry_price=开盘、cost=股数×开盘）；
2. 开盘 > 限价 → 放弃，不写持仓、意向置 invalidated；
3. 一个行业拆 2 只，可以一只成交一只放弃（按 leg 判，不按 order 判）；
4. 现金不够时卖国债补足（腿 1 优先），恒等式不破。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ANALYSIS = REPO / "analysis"
sys.path.insert(0, str(ANALYSIS))

import etf_watch_account as ACC  # noqa: E402
import etf_watch_settle_fills as SF  # noqa: E402


def _acct(cash: float = 100_000.0, defensive: float = 500_000.0) -> dict:
    return dict(
        asof="2026-12-03",
        state=dict(
            equity=600_000.0,
            cash=cash,
            defensive=dict(value=defensive, weight=defensive / 600_000),
            leg1=dict(value=0.0, positions=[]),
        ),
    )


def _orders() -> dict:
    return dict(asof="2026-12-03", orders=[
        dict(industry="军工", legs=[
            dict(symbol="512710.SH", name="军工龙头", close=0.572, limit=0.589, shares=87800),
            dict(symbol="512660.SH", name="军工国泰", close=0.988, limit=1.018, shares=50800),
        ]),
    ])


def _patch(monkeypatch, opens: dict, closes: dict | None = None):
    monkeypatch.setattr(SF, "_next_session", lambda asof: "2026-12-04")
    monkeypatch.setattr(SF, "_opens", lambda session, syms: opens)
    monkeypatch.setattr(ACC, "_etf_closes", lambda session, syms: closes or {})


def test_settle_fills_all_legs(monkeypatch):
    _patch(monkeypatch,
           opens={"512710.SH": 0.575, "512660.SH": 0.994},
           closes={"512710.SH": 0.564, "512660.SH": 0.970})
    new, res = SF.settle(_orders(), _acct())

    assert res["filled"] == ["军工"]
    assert res["invalidated"] == []
    assert res["positions"] == 2
    pos = new["state"]["leg1"]["positions"]
    assert {p["symbol"] for p in pos} == {"512710.SH", "512660.SH"}
    p0 = next(p for p in pos if p["symbol"] == "512710.SH")
    # 成交价 = 开盘价（不是限价、不是信号收盘）
    assert p0["entry_price"] == 0.575
    assert p0["cost"] == round(87800 * 0.575, 2)
    assert p0["hold"] == 20 and p0["remaining"] == 20
    # 恒等式：权益 = 现金 + 债券 + 腿1
    st = new["state"]
    assert abs(st["equity"] - (st["cash"] + st["defensive"]["value"] + st["leg1"]["value"])) < 2


def test_settle_all_rejected_writes_nothing(monkeypatch):
    # 开盘 0.60 高于限价 0.589 → 放弃
    _patch(monkeypatch, opens={"512710.SH": 0.60, "512660.SH": 1.02})
    new, res = SF.settle(_orders(), _acct())

    assert res["invalidated"] == ["军工"]
    assert res["filled"] == []
    assert new["state"]["leg1"]["positions"] == []
    # 未成交不碰资金
    assert new["state"]["cash"] == 100_000.0


def test_settle_partial_fill_per_leg(monkeypatch):
    # 512710 成交（0.575 ≤ 0.589），512660 放弃（1.02 > 1.018）
    _patch(monkeypatch,
           opens={"512710.SH": 0.575, "512660.SH": 1.02},
           closes={"512710.SH": 0.564})
    new, res = SF.settle(_orders(), _acct())

    assert res["filled"] == ["军工"]          # 行业层面：至少一条腿成交 → filled
    assert res["positions"] == 1
    assert new["state"]["leg1"]["positions"][0]["symbol"] == "512710.SH"


def test_settle_sells_bond_when_cash_short(monkeypatch):
    _patch(monkeypatch, opens={"512710.SH": 0.575, "512660.SH": 0.994})
    new, res = SF.settle(_orders(), _acct(cash=10_000.0, defensive=500_000.0))

    st = new["state"]
    cost = res["cost"]
    fee = res["fee"]
    # 现金不足 → 卖国债补足，现金归零
    assert cost > 10_000
    assert st["cash"] == 0.0
    assert abs(st["defensive"]["value"] - (500_000.0 - (cost + fee - 10_000.0))) < 2
    assert abs(st["equity"] - (st["cash"] + st["defensive"]["value"] + st["leg1"]["value"])) < 2


# ---------- intents 推进 ----------

def test_intents_settle_fills_marks_states(tmp_path, monkeypatch):
    import json
    import etf_intents
    etf_intents.configure(tmp_path)
    try:
        base = dict(schema_version=etf_intents.SCHEMA_VERSION, updated_at=None, asof=None,
                    intents=[
                        dict(industry="军工", symbol="512710.SH", state="open", first_seen="2026-12-02"),
                        dict(industry="电子", symbol="588170.SH", state="open", first_seen="2026-12-02"),
                        dict(industry="银行", symbol="512800.SH", state="filled", first_seen="2026-11-10"),
                    ], orphans=[])
        out = tmp_path / "etf_intraday" / "intents.json"
        out.parent.mkdir(parents=True)
        out.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")

        res = etf_intents.settle_fills(["军工"], ["电子"], date="2026-12-04",
                                       reasons={"电子": "开盘高于限价，未成交即放弃"})
        assert res["changed"] == 2

        d = json.loads(out.read_text(encoding="utf-8"))
        by = {i["industry"]: i["state"] for i in d["intents"]}
        assert by["军工"] == "filled"
        assert by["电子"] == "invalidated"
        assert by["银行"] == "filled"          # 非 open 的绝不动
    finally:
        etf_intents.configure(None)
