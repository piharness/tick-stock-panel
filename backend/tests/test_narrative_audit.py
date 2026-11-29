"""事件解剖（narrative_audit）的单测 —— 只测口径与结算，不碰真实分区。

四条不变量：
  1. crosssec 的 R² 与系数方向要能被一段人造数据复现（否则页面上的「44%」无法复核）；
  2. 假设在指标缺失时必须是 pending，不能拿 0 冒充「零变化」（两融 T−6 披露，最容易踩）；
  3. 审计文件只写一次：已冻结的 crosssec 不被重算覆盖；
  4. 没有审计文件的事件返回 None，前端据此不渲染。
"""
from __future__ import annotations

import json
from datetime import date, timedelta

import numpy as np
import polars as pl

from app.services import narrative_audit as na


def _fake_daily(tmp_path, n_sym: int = 600, n_day: int = 45) -> date:
    """人造日线：当日收益 = −0.6 × 前 20 日收益 + 噪声。

    d0 取最后一天；前 20 日收益在这份数据里就是「前 21 行到前 1 行」的累计。
    """
    rng = np.random.default_rng(7)
    days = [date(2026, 9, 1) + timedelta(days=i) for i in range(n_day)]
    rows = []
    for k in range(n_sym):
        sym = f"{600000 + k}.SH"
        px = 10.0
        for i, d in enumerate(days):
            rows.append({"symbol": sym, "date": d, "open": px, "high": px, "close": px, "amount": 1e8})
        # 重新按「收益路径」生成，保证 ret20_pre 有横截面差异
        r20 = rng.normal(0, 0.12)
        drift = r20 / 20.0
        px = 10.0
        for i, d in enumerate(days):
            shock = -0.6 * r20 if i == n_day - 1 else 0.0
            r = drift + shock + rng.normal(0, 0.004)
            px = px * (1 + r)
            rows[-n_day + i] = {"symbol": sym, "date": d, "open": px, "high": px * 1.001,
                                "close": px, "amount": 1e8}
    df = pl.DataFrame(rows)
    base = tmp_path / "kline_daily" / "date=2026-09"
    base.mkdir(parents=True)
    df.write_parquet(base / "part.parquet")
    return days[-1]


def test_crosssec_能复现负系数(tmp_path):
    d0 = _fake_daily(tmp_path)
    cs = na.crosssec(tmp_path, d0.isoformat())
    assert cs is not None
    assert cs["n"] == 600
    assert cs["regression"]["coef_std"][0] < -0.2  # 前期跌得多 → 当日涨得多
    assert cs["regression"]["r2"] > 0.1
    assert cs["spearman"] < 0


def test_ensure_只冻结一次(tmp_path):
    d0 = _fake_daily(tmp_path)
    first = na.ensure(tmp_path, d0.isoformat())
    assert first and first["crosssec"]
    first["crosssec"]["n"] = 1  # 模拟外部改动后重新写入
    na._save(tmp_path, d0.isoformat(), first)

    again = na.ensure(tmp_path, d0.isoformat())
    assert again["crosssec"]["n"] == 1  # 已存在就不再重算


def test_ensure_日线不足时返回_None(tmp_path):
    assert na.ensure(tmp_path, "2026-11-27") is None


def _write_audit(tmp_path, d0: str, hyps: list[dict]) -> None:
    p = na.audit_path(tmp_path, d0)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        "version": 1, "engine_version": na.ENGINE_VERSION, "date": d0,
        "frozen_at": "2026-11-29", "corpus": None, "time_split": None,
        "narratives": [], "hypotheses": hyps, "crosssec": None,
    }, ensure_ascii=False), encoding="utf-8")


def test_假设_指标缺失时_pending(tmp_path):
    d0 = "2026-11-27"
    _write_audit(tmp_path, d0, [{
        "id": "H1", "claim": "时钟", "rule": "两融 < 100 亿", "at": "T+1",
        "check": {"all": [
            {"metric": "margin_chg_yi", "op": "lt", "threshold": 100, "unit": " 亿"},
            {"metric": "t1_ret_pct", "op": "gt", "threshold": 0, "unit": "%"},
        ]},
    }])
    m = {"margin_chg_yi": None, "t1_ret_pct": 1.2}
    status, reading = na._eval({"all": [
        {"metric": "margin_chg_yi", "op": "lt", "threshold": 100},
        {"metric": "t1_ret_pct", "op": "gt", "threshold": 0},
    ]}, m)
    assert status == "pending"
    assert "待数据" in reading


def test_假设_hit_与_miss(tmp_path):
    hit = {"all": [{"metric": "t1_body_pct", "op": "lt", "threshold": 0},
                   {"metric": "t1_limit_up", "op": "lt", "threshold": 200}]}
    assert na._eval(hit, {"t1_body_pct": -0.8, "t1_limit_up": 168})[0] == "hit"
    assert na._eval(hit, {"t1_body_pct": -0.8, "t1_limit_up": 320})[0] == "miss"


def test_build_无审计文件返回_None(tmp_path):
    ev = {"date": "2026-11-27", "settled_through": "2026-11-27"}
    assert na.build(tmp_path, ev) is None


def test_metrics_两融当日不判零变化(tmp_path):
    """两融在冲击日首次出现时 latest−base 恒为 0，必须留白。"""
    d = ["2026-11-25", "2026-11-26", "2026-11-27"]
    (tmp_path / "margin").mkdir()
    pl.DataFrame({
        "date": d,
        "fin_balance": [22000.0, 21900.0, 21800.0],
        "fin_buy": [1000.0] * 3,
        "fin_net_buy": [-100.0] * 3,
        "short_balance": [100.0] * 3,
        "total_balance": [22100.0] * 3,
        "float_mktcap": [800000.0] * 3,
        "fin_pct_float": [2.5] * 3,
        "index_level": [4000.0] * 3,
        "index_chg_pct": [0.1] * 3,
    }).write_parquet(tmp_path / "margin" / "daily.parquet")

    m = na.metrics(tmp_path, {"date": "2026-11-27"})
    assert m["margin_as_of"] == "2026-11-27"
    assert "margin_chg_yi" not in m


def test_metrics_两融取T加1而非最新日(tmp_path):
    """两融 T−6 披露：等数据追上 12-05 时，H1 问的仍是 11-30 的变化。"""
    d = ["2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01", "2026-12-05"]
    (tmp_path / "margin").mkdir()
    pl.DataFrame({
        "date": d,
        "fin_balance": [22000.0, 21900.0, 21950.0, 22010.0, 22200.0],
        "fin_buy": [1000.0] * 5,
        "fin_net_buy": [-100.0] * 5,
        "short_balance": [100.0] * 5,
        "total_balance": [22100.0] * 5,
        "float_mktcap": [800000.0] * 5,
        "fin_pct_float": [2.5] * 5,
        "index_level": [4000.0] * 5,
        "index_chg_pct": [0.1] * 5,
    }).write_parquet(tmp_path / "margin" / "daily.parquet")

    m = na.metrics(tmp_path, {"date": "2026-11-27"})
    assert m["margin_t1_date"] == "2026-11-30"
    assert m["margin_chg_yi"] == 50.0  # 21950 − 21900，不是 22200 − 21900


def test_verdict_组合判定优先级():
    """两条都结算才下组合结论；一条还 pending 时只允许单条规则命中。"""
    V = [
        {"when": {"H2": "hit", "H3": "hit"}, "tag": "都兑现", "tone": "ok", "text": ""},
        {"when": {"H2": "miss", "H3": "miss"}, "tag": "都未满足", "tone": "danger", "text": ""},
        {"when": {"H2": "hit"}, "tag": "只 H2", "tone": "warn", "text": ""},
        {"when": {"H3": "hit"}, "tag": "只 H3", "tone": "warn", "text": ""},
    ]
    assert na.verdict_of({"H2": "miss", "H3": "miss"}, V)["tag"] == "都未满足"
    assert na.verdict_of({"H2": "hit", "H3": "hit"}, V)["tag"] == "都兑现"
    assert na.verdict_of({"H2": "hit", "H3": "pending"}, V)["tag"] == "只 H2"
    assert na.verdict_of({"H2": "manual", "H3": "hit"}, V)["tag"] == "只 H3"
    assert na.verdict_of({"H2": "pending", "H3": "pending"}, V) is None


def test_verdict_空规则不误判():
    assert na.verdict_of({"H2": "miss"}, [{"when": {}, "tag": "x"}]) is None
    assert na.verdict_of({"H2": "miss"}, None) is None


def test_观察覆盖自动判定(tmp_path, monkeypatch):
    """人看过一遍就该覆盖脚本——即使 check 能算。"""
    d0 = "2026-11-27"
    obj = {
        "version": 1, "engine_version": na.ENGINE_VERSION, "date": d0,
        "frozen_at": "2026-11-29", "corpus": None, "time_split": None, "narratives": [],
        "crosssec": None,
        "hypotheses": [{
            "id": "H5c", "claim": "汇率", "rule": "贬值 >1%", "at": "T+5",
            "check": {"all": [{"metric": "t1_ret_pct", "op": "gt", "threshold": 99}]},
        }],
        "observations": [{
            "id": "H5c", "as_of": "2026-11-29", "status": "pending",
            "reading": "基线：USDCNH 6.6551，5 日升值 0.57%",
        }],
    }
    path = na.audit_path(tmp_path, d0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(na, "metrics", lambda *a, **k: {"t1_ret_pct": 100.0})

    out = na.build(tmp_path, {"date": d0, "settled_through": d0})
    h = out["hypotheses"][0]
    assert h["status"] == "pending"  # 不是 check 算出来的 hit
    assert "6.6551" in h["reading"]
    assert h["observed_at"] == "2026-11-29"
