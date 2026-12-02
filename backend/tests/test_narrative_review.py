"""每日复盘的纯函数单测 —— 只测「文字是否由数据决定」，不碰真实分区。

三件事必须成立，否则每天读到的就不是复盘：
  1. 宽 / 浅 / 偏 三个判断由数字推出来，不是形容词；
  2. 点火日必须给三态 playbook 与失败线，否则「明天怎么办」是空话；
  3. 同一份数据两次生成必须逐字相同（否则「昨天说过的」无法被今天检验）。
"""
from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from app.services import narrative_review as nr


def _f(**kw) -> dict:
    base = {
        "date": "2026-11-27", "prev_date": "2026-11-26",
        "median_pct": 7.01, "prev_median_pct": -0.79,
        "above20": 18.4, "prev_above20": 7.1, "above20_d5": 7.6, "d_above_pp": 11.3,
        "limit_up": 428, "prev_limit_up": 67, "limit_down": 1,
        "first_board": 399, "ge2": 29, "max_consec": 6, "broken": 31, "seal_rate": 86.6,
        "up_share": 96.9, "amount_yi": 20173, "prev_amount_yi": 13260, "amt_ratio": 1.25,
        "shock": True, "regime": "washout", "pos250": 14.2, "r60": -12.3,
        "state": "strong", "phase": "repair",
        "hs300_ret": 4.17, "hs300_ret5": 3.2, "cyb_ret": 11.61, "kc50_ret": 15.07,
        "csi1000_ret": 8.15, "sz50_ret": 2.94, "bank_ret": -1.72, "div_ret": 0.07,
        "hs300_close": 4063.06, "hs300_low": 3883.8, "hs300_open": 3909.0,
        "tops": [{"name": "存储芯片", "lu": 72, "boards": 3}],
        "margin": {"as_of": "2026-11-19", "balance_yi": 21927, "chg5_yi": -811, "pct_float": 2.52},
        "n_days": 382,
    }
    base.update(kw)
    return base


def test_shape_宽浅偏():
    sh = nr._shape(_f())
    assert sh["wide"] and sh["shallow"] and sh["skewed"]
    assert sh["share"] > 90


def test_shape_窄深不偏():
    sh = nr._shape(_f(up_share=60, first_board=20, limit_up=100, max_consec=12, cyb_ret=1.0, sz50_ret=1.2))
    assert not sh["wide"] and not sh["shallow"] and not sh["skewed"]


def test_点火日_给出首仓与形态():
    sec = nr._s_today(_f(), "shock", None)
    text = " ".join(sec["ps"])
    assert "洗盘档" in text and "25%" in text
    assert "β 行情" in text


def test_点火日_明日三态与失败线():
    ev = {"date": "2026-11-27", "thresholds": {"stop_below": 3883.8}}
    sec = nr._s_next(_f(), "shock", ev)
    pb = sec["playbook"]
    assert pb["stop"] == 3883.8
    assert pb["if_up"] and pb["if_flat"] and pb["if_down"]
    assert all(c["result"] == "pending" for c in pb["checks"])


def test_无事件日不硬凑判断():
    sec = nr._s_next(_f(shock=False, regime="washout"), "quiet", None)
    assert "没有事件" in " ".join(sec["ps"])
    assert sec["playbook"]["checks"]


def test_verdict_点火日结论先行():
    v = nr._verdict(_f(), "shock", None)
    assert "β 行情" in v and "25%" in v
    assert "第三天" in v


def test_verdict_无事件日维持原仓():
    v = nr._verdict(_f(shock=False), "quiet", None)
    assert "维持原仓位" in v


def test_verdict_同数据同文字():
    assert nr._verdict(_f(), "shock", None) == nr._verdict(_f(), "shock", None)


def _write_hist(tmp, n=80, spike_at=None):
    from app.services import shock_rules

    # 默认把冲击放在最后一天：复盘写的是「今天」，不是「一个月前」。
    spike_at = n - 1 if spike_at is None else spike_at
    dates = [date(2026, 1, 5) + timedelta(days=i) for i in range(n)]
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
    h = pl.DataFrame({
        "date": dates, "up_count": [4000] * n, "down_count": [1300] * n,
        "above_ma20_pct": above, "median_pct": med, "total_amount": amt,
        "limit_up": [50] * n, "limit_down": [2] * n, "first_board": [40] * n,
        "max_consecutive": [5] * n, "broken_limit": [5] * n, "seal_rate": [0.8] * n,
        "ge2_count": [3] * n, "phase": ["repair"] * n, "state": ["weak"] * n,
    })
    (tmp / "regime_history").mkdir()
    h.write_parquet(tmp / "regime_history" / "part.parquet")
    return shock_rules.detect(h)


def test_build_同数据同文字(tmp_path, monkeypatch):
    h = _write_hist(tmp_path)
    dates = h["date"].to_list()
    close = [4000 + i for i in range(len(dates))]
    px = pl.DataFrame({
        "symbol": ["000300.SH"] * len(dates), "date": dates,
        "open": close, "high": [c * 1.01 for c in close],
        "low": [c * 0.99 for c in close], "close": close,
    })
    monkeypatch.setattr(nr.narrative_ledger, "_index_px", lambda _d: px)
    monkeypatch.setattr(nr.narrative_ledger, "_recent_amount", lambda *a, **k: {})

    a = nr.build(tmp_path)
    b = nr.build(tmp_path)
    assert a["ok"] and a["kind"] == "shock"
    assert [s["h"] for s in a["sections"]] == [
        "今天是什么日子", "和昨天比，什么变了", "为什么发生",
        "昨天的判断对了吗", "明天怎么办", "长期假设",
    ]
    assert a["sections"] == b["sections"]
    assert a["playbook"] == b["playbook"]
