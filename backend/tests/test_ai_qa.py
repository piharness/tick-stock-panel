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

from datetime import date, timedelta
from types import SimpleNamespace

import polars as pl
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


def _write_regime_history(data_dir, rows):
    """写最小 regime_history parquet（列语义与 regime_builder 一致）。"""
    df = pl.DataFrame({
        "date": [r["date"] for r in rows],
        "limit_up": [r["limit_up"] for r in rows],
        "up_ratio": [r["up_ratio"] for r in rows],
        "median_pct": [r["median_pct"] for r in rows],
        "max_consecutive": [r["max_consecutive"] for r in rows],
    }, schema_overrides={"date": pl.Date})
    p = data_dir / "regime_history"
    p.mkdir(parents=True, exist_ok=True)
    df.write_parquet(p / "part.parquet")


def _analog_history_rows(n_pairs: int = 15):
    """弱-强交替：每个强日（前日弱势 + 普涨 + 涨停 80 + 最高板 2）命中 C。

    up_ratio 是涨跌家数比，up_pct = r/(1+r)：0.3 → 0.2308；9.0 → 0.90。
    """
    rows = []
    start = date(2026, 11, 1)
    for i in range(n_pairs):
        weak_day = start + timedelta(days=2 * i)
        strong_day = weak_day + timedelta(days=1)
        rows.append({"date": weak_day, "limit_up": 20, "up_ratio": 0.3,
                     "median_pct": 0.01, "max_consecutive": 5})
        rows.append({"date": strong_day, "limit_up": 80, "up_ratio": 9.0,
                     "median_pct": 0.01, "max_consecutive": 2})
    return rows


def test_regime_analog_marks_today_hit_c(_tmp_data):
    rows = _analog_history_rows()
    _write_regime_history(_tmp_data, rows)
    as_of = rows[-1]["date"].isoformat()
    block, ctx = ai_qa._regime_analog_block(_tmp_data, as_of)

    assert ctx["today_as_of"] == as_of
    assert ctx["today_status"] == "hit_c"
    assert (ctx["today_a"], ctx["today_b"], ctx["today_c"]) == (1, 1, 1)
    # 历史统计仍照旧给出，且 C 的说明不再声称「最接近今日形态」
    assert ctx["C A 与 B 同时成立"]["n"] == 15
    assert ctx["A 前日弱势 + 当日普涨"]["n"] == 15
    assert f"今日（as_of={as_of}）" in block
    assert "A=是、B=是、C=是" in block
    assert "今日命中 C" in block
    assert "不是今日已确认形态" not in block  # 命中时允许说命中，但历史分布仍只是参照
    assert "最接近「今日」这一形态" not in block


def test_regime_analog_marks_today_not_matching(_tmp_data):
    rows = _analog_history_rows()
    _write_regime_history(_tmp_data, rows)
    # 最后一个弱日：前日强势（prev_up=0.90）+ 涨停 20 + 最高板 5 → A/B/C 全否
    as_of = rows[-2]["date"].isoformat()
    block, ctx = ai_qa._regime_analog_block(_tmp_data, as_of)

    assert ctx["today_status"] == "none"
    assert (ctx["today_a"], ctx["today_b"], ctx["today_c"]) == (0, 0, 0)
    assert "A=否、B=否、C=否" in block
    assert "今日不满足任何条件" in block
    assert "今日命中" not in block
    # 不满足条件时历史分布仍保留作参照
    assert ctx["C A 与 B 同时成立"]["n"] == 15


def test_regime_analog_today_missing_date_is_no_record(_tmp_data):
    rows = _analog_history_rows()
    _write_regime_history(_tmp_data, rows)
    future = (rows[-1]["date"] + timedelta(days=30)).isoformat()
    block, ctx = ai_qa._regime_analog_block(_tmp_data, future)

    assert ctx["today_status"] == "no_record"
    assert (ctx["today_a"], ctx["today_b"], ctx["today_c"]) == (-1, -1, -1)
    assert "没有当日记录" in block
    assert "无法判定" in block
    assert "今日命中" not in block
    assert "今日（as_of" in block
    assert ctx["C A 与 B 同时成立"]["n"] == 15  # 历史分布仍作参照


def test_regime_analog_today_without_prev_day_is_unknown(_tmp_data):
    """首日没有 prev_up：A/C 无法判定，不能把缺失当成不满足或命中。"""
    rows = _analog_history_rows()
    _write_regime_history(_tmp_data, rows)
    first = rows[0]["date"].isoformat()
    block, ctx = ai_qa._regime_analog_block(_tmp_data, first)

    assert ctx["today_status"] == "unknown"
    assert ctx["today_a"] == -1
    assert ctx["today_b"] == 0
    assert ctx["today_c"] == 0
    assert "A=无法判定" in block
    assert "今日命中" not in block
    assert "不是今日已确认形态" in block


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
