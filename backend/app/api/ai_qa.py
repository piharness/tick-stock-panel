"""AI 问盘 API —— 流式回答 + 记录持久化 + 事后验证。

路由前缀: /api/ai-qa

端点:
  POST /ask                流式回答某一交易日的某个问题 (NDJSON)
  GET  /records            历史记录列表
  POST /records            保存一条记录
  DELETE /records/{id}     删除一条记录
  GET  /dates              可选日期（最近有 regime 数据的交易日，供时间控件收口）
  GET  /outcome            某日之后的实际走势（回看时判断"这条判断后来对了吗"）

与 /api/market-recap 的关系：同一套 NDJSON 协议与持久化机制，不同的问题形态。
前端可以复用同一个流解析器。
"""
from __future__ import annotations

import logging
from datetime import date as date_cls
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.services import ai_qa_records
from app.services.ai_qa import forward_outcome, qa_stream, update_stream as qa_update_stream
from app.services.ndjson_heartbeat import with_heartbeat

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ai-qa", tags=["ai-qa"])

# 问题长度上限。不是模型限制，是「一句话提问」的体量约定：
# 再长就不是提问而是贴文档，贴文档会让旁证被正文淹没，也会把 prompt 顶到截断。
MAX_QUESTION_CHARS = 2000


class AskRequest(BaseModel):
    """一次提问。"""
    question: str
    as_of: str | None = None   # 回答针对的交易日；缺省取最新有数据日


class SaveRecordRequest(BaseModel):
    """保存一条问盘记录。"""
    as_of: str
    question: str
    content: str
    summary: str = ""
    model: str = ""
    context: dict | None = None
    # 生成时所处时段：早盘 / 午后 / 收盘后。接续更新靠它判断「这一段是否已经更新过」。
    session: str = ""
    # 生成时的结构化读数：收盘接续要用它逐项对照，只有 summary 会退化成"指数涨了多少"。
    snapshot: dict | None = None


class UpdateRequest(BaseModel):
    """请求为某条记录生成接续更新。正文与快照由后端从记录里读，不信任前端回传。"""
    record_id: str


class AppendUpdateRequest(BaseModel):
    """把一段接续写入记录。"""
    session: str
    content: str
    model: str = ""
    snapshot: dict | None = None
    context: dict | None = None


def _parse_date(value: str | None, field: str = "as_of") -> date_cls | None:
    if not value:
        return None
    try:
        return date_cls.fromisoformat(value)
    except ValueError:
        raise HTTPException(400, f"{field} 格式应为 YYYY-MM-DD，收到: {value}")


@router.post("/ask")
async def ask(request: Request, req: AskRequest):
    """AI 问盘 —— NDJSON 流式返回。

    先装配当日市场总览与两块旁证（昨日涨跌分组 / 历史同类形态前瞻），
    再流式调用 LLM。旁证装配耗时在百毫秒量级，前端会先收到 meta 事件。

    协议:
      {"type":"meta","as_of","model","summary","context":{"reaction":…,"analog":…}}
      {"type":"delta","content":"..."}
      {"type":"error","message":"..."}
      {"type":"done"}
    """
    repo = request.app.state.repo
    quote_service = getattr(request.app.state, "quote_service", None)
    depth_service = getattr(request.app.state, "depth_service", None)

    if not (req.question or "").strip():
        raise HTTPException(400, "请先写下要问的问题")
    if len(req.question.strip()) > MAX_QUESTION_CHARS:
        raise HTTPException(400, f"问题太长了，上限 {MAX_QUESTION_CHARS} 字")

    as_of = _parse_date(req.as_of)

    async def stream_gen():
        async for chunk in with_heartbeat(
            qa_stream(repo, quote_service, depth_service, as_of, req.question),
        ):
            yield chunk + "\n"

    return StreamingResponse(
        stream_gen(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/update")
async def update(request: Request, req: UpdateRequest):
    """收盘接续 —— NDJSON 流式返回。

    与 `/ask` 的区别：不新生成一份回答，而是拿记录里**早盘那段原文 + 当时的读数**
    与现在的盘面对照，输出「哪条成立 / 哪条被证伪 / 哪条今天验不了 + 明天盯什么」。

    协议同 /ask，meta 多带 session / kind / snapshot。
    """
    repo = request.app.state.repo
    quote_service = getattr(request.app.state, "quote_service", None)
    depth_service = getattr(request.app.state, "depth_service", None)

    record = ai_qa_records.get_record(req.record_id)
    if not record:
        raise HTTPException(404, "记录不存在")
    if not (record.get("content") or "").strip():
        raise HTTPException(400, "这条记录没有正文，无法接续")

    as_of = _parse_date(record.get("as_of"))
    morning_context = record.get("context") or {}

    async def stream_gen():
        async for chunk in with_heartbeat(
            qa_update_stream(
                repo, quote_service, depth_service,
                as_of=as_of,
                question=record.get("question") or "",
                morning_content=record.get("content") or "",
                morning_snapshot=record.get("snapshot") or {},
                morning_reaction=morning_context.get("reaction"),
            ),
        ):
            yield chunk + "\n"

    return StreamingResponse(
        stream_gen(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/records/{record_id}/updates")
def append_update(record_id: str, req: AppendUpdateRequest):
    """把一段接续追加进记录（不覆盖早盘原文）。"""
    if not (req.content or "").strip():
        raise HTTPException(400, "接续正文为空")

    from app.market_time import cn_now

    update = {
        "at": cn_now().replace(tzinfo=None).isoformat(timespec="seconds"),
        "session": req.session or "close",
        "content": req.content,
        "model": req.model,
        "snapshot": req.snapshot or {},
        "context": req.context or {},
    }
    record = ai_qa_records.append_update(record_id, update)
    if not record:
        raise HTTPException(404, "记录不存在")
    return {"ok": True, "record": record}


# ================================================================
# 记录 CRUD
# ================================================================

@router.get("/records")
def list_records():
    """历史问盘记录（按 created_at 降序）。"""
    return {"records": ai_qa_records.list_records()}


@router.post("/records")
def save_record(req: SaveRecordRequest):
    """保存一条记录。同一天同一个问题重复保存是允许的 —— 重问一次就是要留两版。"""
    try:
        record = ai_qa_records.save_record({
            "as_of": req.as_of,
            "question": req.question,
            "content": req.content,
            "summary": req.summary,
            "model": req.model,
            "context": req.context or {},
            "session": req.session or "morning",
            "snapshot": req.snapshot or {},
            "updates": [],
        })
    except Exception as e:  # noqa: BLE001
        logger.exception("ai_qa: save record failed: %s", e)
        raise HTTPException(500, f"保存失败: {e}")
    return {"ok": True, "record": record}


@router.delete("/records/{record_id}")
def delete_record(record_id: str):
    ok = ai_qa_records.delete_record(record_id)
    if not ok:
        raise HTTPException(404, "记录不存在")
    return {"ok": True}


# ================================================================
# 时间控件与事后验证
# ================================================================

@router.get("/dates")
def available_dates(
    request: Request,
    limit: int = Query(default=90, ge=1, le=600),
):
    """可回看的交易日（倒序）+ 主数据最新日。

    两个日期不是一回事，所以分开给：
      - `dates`       = regime_history 里的日期，**盘后**才有，用于事后验证；
      - `latest_market` = 行情数据的最新日，**盘中就有**，是「今天」这个提问对象的日期。

    只给 `dates` 会让页面在盘中把「数据日」显示成昨天 —— 用户明明在问今天。
    """
    repo = request.app.state.repo
    latest_market = None
    try:
        from app.services.screener import ScreenerService

        d = ScreenerService(repo).latest_date()
        latest_market = d.isoformat() if d else None
    except Exception as e:  # noqa: BLE001
        logger.warning("ai_qa: latest market date failed: %s", e)

    try:
        from app.services.regime_builder import load_regime_history

        hist = load_regime_history(Path(repo.store.data_dir))
        if hist is None or hist.is_empty():
            return {"dates": [], "latest_market": latest_market}
        dates = sorted({str(d) for d in hist["date"].to_list()}, reverse=True)
        return {"dates": dates[:limit], "latest_market": latest_market}
    except Exception as e:  # noqa: BLE001
        logger.warning("ai_qa: available dates failed: %s", e)
        return {"dates": [], "latest_market": latest_market}


@router.get("/outcome")
def outcome(
    request: Request,
    date: str = Query(description="记录所针对的交易日 YYYY-MM-DD"),
):
    """该日之后的实际走势：次日 / 后 3 日 / 后 5 日的全市场中位涨幅累计。

    回看页面用它回答「这条判断后来对了吗」。数据不足时 available=False，
    不补零 —— 零会被读成"平盘"。
    """
    d = _parse_date(date, "date")
    if d is None:
        raise HTTPException(400, "date 必填")
    return forward_outcome(Path(request.app.state.repo.store.data_dir), d.isoformat())
