"""行业核心 · 价格纪律（industry_core）测试。

覆盖：
* 价格带分位方向（PE/PB 越低越便宜；FCF 收益率越高越便宜）；
* 条件清单的边界（行业核心稳定、周期、恐慌、金融业不套用 OCF/负债）；
* 配置指纹稳定且对阈值敏感。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import polars as pl
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.custom.industry_core.routes import build_router
from app.services import industry_core as ic


def _pe_hist() -> pl.DataFrame:
    vals = [10.0 + i for i in range(20)]
    return pl.DataFrame({
        "norm_pe": vals,
        "_year": [2020 + i % 10 for i in range(20)],
    })


def _fcf_hist() -> pl.DataFrame:
    vals = [0.02 + i * 0.005 for i in range(20)]
    return pl.DataFrame({
        "norm_fcf_yield": vals,
        "_year": [2020 + i % 10 for i in range(20)],
    })


def test_zone_from_pct_and_method_bands_direction():
    assert ic._zone_from_pct(0.05, "low") == "extreme"
    assert ic._zone_from_pct(0.10, "low") == "cheap"
    assert ic._zone_from_pct(0.50, "low") == "fair"
    assert ic._zone_from_pct(0.90, "low") == "expensive"
    # FCF 收益率越高越便宜
    assert ic._zone_from_pct(0.95, "high") == "extreme"
    assert ic._zone_from_pct(0.80, "high") == "cheap"

    pe = ic._method_bands("norm_pe", _pe_hist(), current_price=110.0,
                          per_share=10.0, current_value=11.0)
    assert pe is not None
    assert pe["zone"] == "cheap"
    assert pe["bands"]["cheap"][0] < pe["bands"]["cheap"][1]
    assert pe["bands"]["cheap"][1] < pe["bands"]["fair"][0]
    assert pe["bands"]["extreme"] < pe["bands"]["cheap"][0]

    fcf = ic._method_bands("norm_fcf_yield", _fcf_hist(), current_price=9.0,
                           per_share=1.0, current_value=0.115)
    assert fcf is not None
    assert fcf["zone"] == "extreme"
    assert fcf["cheap_side"] == "high"
    assert fcf["bands"]["cheap"][0] < fcf["bands"]["fair"][0]


def _row(**over: object) -> dict:
    row = {
        "industry": "机械设备", "core_stable": True, "mcap_rank": 1, "rev_rank": 2,
        "rev_top3_years": 5, "ni_top3_years": 5, "n_years": 10,
        "raw_close": 10.0, "rev_yoy": 0.10, "ni_yoy": 0.12,
        "q_rev_yoy": 0.05, "q_ni_yoy": 0.08, "gm_delta": 0.01,
        "ttm_ni": 2.0e8, "norm_roe": 0.15, "ocf_ni": 1.1, "debt": 0.40,
        "norm_mean_ni": 1.5e8, "cycle_pos": 1.1, "pos_year_ratio": 0.9,
        "norm_rev_cagr": 0.12,
    }
    row.update(over)
    return row


def _bands() -> dict:
    return {
        "zone": "cheap", "distance_to_cheap_pct": 0.05,
        "method": "主锚 = 正常化 PE",
    }


def test_conditions_all_pass_and_fail_closed():
    stress = {"ret20": -0.20, "ret20_pct": 0.10, "dd250": -0.30}
    _checks, verdict = ic._conditions(_row(), _bands(), stress, is_fin=False)
    assert verdict["condition_met"] is True
    assert verdict["passed"] == verdict["total"] == 7

    _checks, verdict = ic._conditions(
        _row(), _bands(), {**stress, "ret20_pct": 0.50}, is_fin=False,
    )
    assert verdict["condition_met"] is False
    assert verdict["status"] == "接近（研究口径）"
    assert "处于自身恐慌区" in verdict["failed"]

    # 缺失财务字段不能当通过
    _checks, verdict = ic._conditions(
        _row(ni_yoy=None), _bands(), stress, is_fin=False,
    )
    assert verdict["condition_met"] is False
    assert "盈利未恶化" in verdict["failed"]

    # 金融业不套用 OCF/NI、负债率、毛利率阈值
    fin = _row(industry="银行", ocf_ni=None, debt=None, gm_delta=None)
    _checks, verdict = ic._conditions(fin, _bands(), stress, is_fin=True)
    assert verdict["condition_met"] is True


def test_config_hash_stable_and_threshold_sensitive(monkeypatch):
    h = ic.config_hash()
    assert h == ic.config_hash() and len(h) == 12
    monkeypatch.setattr(ic, "MIN_NORM_ROE", 0.12)
    assert ic.config_hash() != h


def test_growth_ttm_anchor_exempts_cycle_gate():
    stress = {"ret20": -0.20, "ret20_pct": 0.10, "dd250": -0.30}
    growth = _row(cycle_pos=2.0, norm_rev_cagr=0.15)
    _checks, verdict = ic._conditions(
        growth, {**_bands(), "primary": "ttm_pe"}, stress, is_fin=False,
    )
    assert verdict["condition_met"] is True
    _checks, verdict = ic._conditions(
        growth, {**_bands(), "primary": "norm_pe"}, stress, is_fin=False,
    )
    assert "周期位置不高" in verdict["failed"]


def test_api_gzip_etag_and_stale(tmp_path):
    folder = tmp_path / "industry_core"
    folder.mkdir()
    payload = {
        "version": ic.VERSION, "config_hash": ic.config_hash(),
        "as_of": "2026-12-30", "generated_at": "2026-12-30",
        "summary": {"industries": 2, "cores": 2}, "market": None, "cores": [],
        "caveat": "x", "evidence": None, "prereg_doc": ic.PREREG_DOC,
    }
    (folder / "latest.json").write_text(json.dumps(payload), encoding="utf-8")
    pl.DataFrame({"as_of": ["2026-12-30"]}).write_parquet(
        tmp_path / "stock_state_progress.parquet"
    )
    app = FastAPI()
    app.include_router(build_router())
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    client = TestClient(app)

    res = client.get("/api/industry-core", headers={"Accept-Encoding": "gzip"})
    assert res.status_code == 200
    assert res.headers.get("content-encoding") == "gzip"
    body = res.json()
    assert body["available"] is True and body["stale"] is False
    assert body["page_as_of"] == "2026-12-30"
    etag = res.headers.get("etag")
    assert etag and res.headers.get("vary") == "Accept-Encoding"
    res2 = client.get("/api/industry-core", headers={"If-None-Match": etag})
    assert res2.status_code == 304 and res2.content == b""

    pl.DataFrame({"as_of": ["2026-12-29"]}).write_parquet(
        tmp_path / "stock_state_progress.parquet"
    )
    res3 = client.get("/api/industry-core")
    assert res3.status_code == 200 and res3.json()["stale"] is True


def test_refresh_snapshot_attaches_forward_ledger(tmp_path, monkeypatch):
    from app.services import industry_core_forward as forward

    payload = {
        "version": ic.VERSION, "config_hash": ic.config_hash(), "as_of": "2026-12-30",
        "summary": {"cores": 1}, "cores": [], "caveat": "x",
    }
    forward_block = {
        "summary": {"signals": 0}, "entries": [], "started_as_of": "2026-12-30",
        "last_evaluated_as_of": "2026-12-30", "config_hash": ic.config_hash(),
        "prereg_doc": forward.PREREG_DOC,
    }
    monkeypatch.setattr(ic, "build_snapshot", lambda _d: payload)
    monkeypatch.setattr(forward, "update_ledger", lambda _d, _s: forward_block)
    out = ic.refresh_snapshot(tmp_path)
    assert out["forward"] == forward_block
    written = json.loads((tmp_path / "industry_core" / "latest.json").read_text(encoding="utf-8"))
    assert written["forward"] == forward_block
