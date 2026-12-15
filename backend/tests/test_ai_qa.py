"""问盘（/api/ai-qa）—— 数据缺失时的降级、记录往返、参数校验。

这组断言针对三个容易写坏的边界：

1. **缺数据要降级成空，不能抛**。两块旁证都是磁盘扫描（enriched 分区、regime_history），
   新装环境里这些目录可能还不存在；如果抛异常，整个提问接口就 500 了，
   而正确答案是"这块旁证本次不可用，照常回答"。
2. **事后验证不补零**。数据不足时必须 available=False，而不是返回 0 ——
   0 会被页面渲染成"平盘"，那是一句假话。
3. **空问题在进入流之前就被挡住**。一旦进了 StreamingResponse，HTTP 200 已经发出，
   错误只能以 NDJSON 事件表达，前端会先闪一下空回答。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import ai_qa as ai_qa_api
from app.config import settings
from app.services import ai_qa


@pytest.fixture(autouse=True)
def _tmp_data(tmp_path, monkeypatch):
    """把 data_dir 指到临时目录：记录存储与旁证扫描都落在这里，不碰生产数据。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path, raising=False)
    return tmp_path


@pytest.fixture
def client(_tmp_data):
    app = FastAPI()
    app.include_router(ai_qa_api.router)
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=str(_tmp_data)))
    return TestClient(app)


# ---------------------------------------------------------------- 缺数据降级
def test_grouped_reaction_returns_empty_when_no_partitions(_tmp_data):
    block, ctx = ai_qa._grouped_reaction_block(_tmp_data, "2026-12-08")
    assert block == ""
    assert ctx == {}


def test_regime_analog_returns_empty_when_no_history(_tmp_data):
    block, ctx = ai_qa._regime_analog_block(_tmp_data, "2026-12-08")
    assert block == ""
    assert ctx == {}


def test_forward_outcome_reports_unavailable_not_zero(_tmp_data):
    out = ai_qa.forward_outcome(_tmp_data, "2026-12-08")
    assert out["available"] is False
    assert "t1" not in out, "数据不足时不得给出次日读数（0 会被读成平盘）"


# ---------------------------------------------------------------- 参数校验
def test_ask_rejects_empty_question_before_streaming(client):
    resp = client.post("/api/ai-qa/ask", json={"question": "   "})
    assert resp.status_code == 400


def test_ask_rejects_malformed_date(client):
    resp = client.post("/api/ai-qa/ask", json={"question": "今天怎么样", "as_of": "2026/12/08"})
    assert resp.status_code == 400


def test_ask_rejects_overlong_question(client):
    """问题再长就不是提问而是贴文档 —— 在进入流之前挡住，别让用户等完才被告知。"""
    resp = client.post("/api/ai-qa/ask", json={"question": "字" * (ai_qa_api.MAX_QUESTION_CHARS + 1)})
    assert resp.status_code == 400
    assert "上限" in resp.json()["detail"]


def test_ask_overlong_question_does_not_reach_stream(client):
    """负控：被拒的请求不产生任何 meta/delta 事件（响应体是普通 JSON 而不是 NDJSON）。"""
    resp = client.post("/api/ai-qa/ask", json={"question": "字" * (ai_qa_api.MAX_QUESTION_CHARS + 1)})
    assert not resp.headers.get("content-type", "").startswith("application/x-ndjson")


def test_available_dates_empty_without_history(client):
    data = client.get("/api/ai-qa/dates").json()
    assert data["dates"] == []
    # 行情最新日与 regime 最新日是两件事，缺数据时也必须各自给字段（可为 null）
    assert "latest_market" in data


def test_outcome_requires_parseable_date(client):
    assert client.get("/api/ai-qa/outcome", params={"date": "bad"}).status_code == 400


# ---------------------------------------------------------------- 记录往返
def test_records_roundtrip_keeps_context_snapshot(client):
    payload = {
        "as_of": "2026-12-08",
        "question": "今天股市的走向有什么猫腻",
        "content": "# 涨的是昨天跌的",
        "summary": "上+0.88% | 涨停86/最高3板",
        "model": "deepseek-v4-pro",
        "context": {
            "reaction": {"prev_day": "2026-12-07", "spearman": -0.521, "groups": [], "total": 5577},
            "has_reaction": True,
        },
    }
    saved = client.post("/api/ai-qa/records", json=payload).json()
    assert saved["ok"] is True
    assert saved["record"]["id"].startswith("aiq_")

    listed = client.get("/api/ai-qa/records").json()["records"]
    assert len(listed) == 1
    # 旁证快照必须原样存下来：回看时正文里引用的数字要能对上
    assert listed[0]["context"]["reaction"]["spearman"] == pytest.approx(-0.521)
    assert listed[0]["model"] == "deepseek-v4-pro"


def test_delete_record_and_missing_id_is_404(client):
    saved = client.post("/api/ai-qa/records", json={
        "as_of": "2026-12-08", "question": "q", "content": "c",
    }).json()
    rid = saved["record"]["id"]
    assert client.delete(f"/api/ai-qa/records/{rid}").json() == {"ok": True}
    assert client.get("/api/ai-qa/records").json()["records"] == []
    assert client.delete(f"/api/ai-qa/records/{rid}").status_code == 404


# ---------------------------------------------------------------- 接续更新
def test_update_unknown_record_is_404(client):
    resp = client.post("/api/ai-qa/update", json={"record_id": "aiq_missing"})
    assert resp.status_code == 404


def test_update_rejects_record_without_content(client):
    """没有正文的记录无法对照，应在进入流之前拒绝。"""
    saved = client.post("/api/ai-qa/records", json={
        "as_of": "2026-12-08", "question": "q", "content": "",
    }).json()
    resp = client.post("/api/ai-qa/update", json={"record_id": saved["record"]["id"]})
    assert resp.status_code == 400


def test_append_update_keeps_morning_content_intact(client):
    """接续只能追加：早盘原文一个字都不能变，否则「早上说了什么」无从对照。"""
    morning = "早盘判断：这是跌深反抽，不是新钱进场；高度崩塌。"
    saved = client.post("/api/ai-qa/records", json={
        "as_of": "2026-12-08", "question": "今天有什么猫腻", "content": morning,
        "session": "morning", "snapshot": {"limit": {"max_boards": 3}},
    }).json()
    rid = saved["record"]["id"]

    resp = client.post(f"/api/ai-qa/records/{rid}/updates", json={
        "session": "close",
        "content": "收盘接续：最高板 3→4，高度那条被部分证伪。",
        "snapshot": {"limit": {"max_boards": 4}},
    })
    assert resp.status_code == 200
    rec = resp.json()["record"]

    assert rec["content"] == morning, "早盘原文被改写了"
    assert len(rec["updates"]) == 1
    assert rec["updates"][0]["session"] == "close"
    assert rec["updates"][0]["snapshot"]["limit"]["max_boards"] == 4
    # 早盘快照也要留着 —— 对照的两端都得在
    assert rec["snapshot"]["limit"]["max_boards"] == 3


def test_append_update_twice_appends_both(client):
    """盘中接过一次、收盘再接一次，两段都要在（去重由前端按 session 做）。"""
    saved = client.post("/api/ai-qa/records", json={
        "as_of": "2026-12-08", "question": "q", "content": "早盘", "session": "morning",
    }).json()
    rid = saved["record"]["id"]
    for sess in ("afternoon", "close"):
        client.post(f"/api/ai-qa/records/{rid}/updates", json={
            "session": sess, "content": f"{sess} 接续",
        })
    rec = client.get("/api/ai-qa/records").json()["records"][0]
    assert [u["session"] for u in rec["updates"]] == ["afternoon", "close"]


def test_append_update_empty_content_is_400(client):
    saved = client.post("/api/ai-qa/records", json={
        "as_of": "2026-12-08", "question": "q", "content": "早盘",
    }).json()
    resp = client.post(f"/api/ai-qa/records/{saved['record']['id']}/updates", json={
        "session": "close", "content": "   ",
    })
    assert resp.status_code == 400


# ---------------------------------------------------------------- 接续更新
def test_update_unknown_record_is_404(client):
    resp = client.post("/api/ai-qa/update", json={"record_id": "aiq_missing"})
    assert resp.status_code == 404


def test_update_rejects_record_without_content(client):
    """没有正文的记录无法对照，应在进入流之前拒绝。"""
    saved = client.post("/api/ai-qa/records", json={
        "as_of": "2026-12-08", "question": "q", "content": "",
    }).json()
    resp = client.post("/api/ai-qa/update", json={"record_id": saved["record"]["id"]})
    assert resp.status_code == 400


def test_append_update_keeps_morning_content_intact(client):
    """接续只能追加：早盘原文一个字都不能变，否则「早上说了什么」无从对照。"""
    morning = "早盘判断：这是跌深反抽，不是新钱进场；高度崩塌。"
    saved = client.post("/api/ai-qa/records", json={
        "as_of": "2026-12-08", "question": "今天有什么猫腻", "content": morning,
        "session": "morning", "snapshot": {"limit": {"max_boards": 3}},
    }).json()
    rid = saved["record"]["id"]

    resp = client.post(f"/api/ai-qa/records/{rid}/updates", json={
        "session": "close",
        "content": "收盘接续：最高板 3→4，高度那条被部分证伪。",
        "snapshot": {"limit": {"max_boards": 4}},
    })
    assert resp.status_code == 200
    rec = resp.json()["record"]

    assert rec["content"] == morning, "早盘原文被改写了"
    assert len(rec["updates"]) == 1
    assert rec["updates"][0]["session"] == "close"
    assert rec["updates"][0]["snapshot"]["limit"]["max_boards"] == 4
    # 早盘快照也要留着 —— 对照的两端都得在
    assert rec["snapshot"]["limit"]["max_boards"] == 3


def test_append_update_twice_appends_both(client):
    """盘中接过一次、收盘再接一次，两段都要在（去重由前端按 session 做）。"""
    saved = client.post("/api/ai-qa/records", json={
        "as_of": "2026-12-08", "question": "q", "content": "早盘", "session": "morning",
    }).json()
    rid = saved["record"]["id"]
    for sess in ("afternoon", "close"):
        client.post(f"/api/ai-qa/records/{rid}/updates", json={
            "session": sess, "content": f"{sess} 接续",
        })
    rec = client.get("/api/ai-qa/records").json()["records"][0]
    assert [u["session"] for u in rec["updates"]] == ["afternoon", "close"]


def test_append_update_empty_content_is_400(client):
    saved = client.post("/api/ai-qa/records", json={
        "as_of": "2026-12-08", "question": "q", "content": "早盘",
    }).json()
    resp = client.post(f"/api/ai-qa/records/{saved['record']['id']}/updates", json={
        "session": "close", "content": "   ",
    })
    assert resp.status_code == 400


def test_update_prompt_snapshot_does_not_rescale_index_pct():
    """overview 的指数 change_pct 已是百分比点（0.096 = +0.096%），快照不能再乘 100。"""
    overview = {
        "as_of": "2026-12-14",
        "indices": [{"name": "上证", "last_price": 3632.58, "change_pct": 0.096}],
        "breadth": {"up": 1, "down": 1, "flat": 0, "up_pct": 50.0,
                    "median_pct": 0.002, "strong_up": 0, "strong_down": 0},
        "limit": {"limit_up": 86, "broken": 10, "limit_down": 2, "max_boards": 3, "seal_rate": 89.5},
        "amount": {"total": 1.2e12},
        "emotion": {"score": 60, "label": "偏暖"},
    }
    snap = ai_qa.build_snapshot(overview)
    block = ai_qa._fmt_snapshot_block(snap, "早盘")
    assert "上证 3632.58（+0.10%）" in block
    assert "+9.60%" not in block
