"""低位潜伏 API。"""
from __future__ import annotations

import gzip
import hashlib
import json

from fastapi import APIRouter, Request, Response

from app.api.kline import _client_accepts_gzip
from app.services import low_position


def _serialized(request: Request, payload: dict) -> Response:
    """1.9MB 的候选 JSON 先 gzip（~250KB），带 ETag/304；一个交易日内不变。"""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    packed = gzip.compress(raw, compresslevel=6)
    etag = '"' + hashlib.blake2b(packed, digest_size=12).hexdigest() + '"'
    headers = {
        "ETag": etag,
        "Cache-Control": "public, max-age=60, must-revalidate",
        "Vary": "Accept-Encoding",
    }
    inm = request.headers.get("if-none-match")
    if inm:
        for part in inm.split(","):
            candidate = part.strip()
            if candidate.startswith("W/"):
                candidate = candidate[2:]
            if candidate == etag or candidate == "*":
                return Response(status_code=304, headers=headers)
    if _client_accepts_gzip(request):
        return Response(content=packed, media_type="application/json",
                        headers={**headers, "Content-Encoding": "gzip"})
    return Response(content=raw, media_type="application/json", headers=headers)


def build_router() -> APIRouter:
    router = APIRouter(prefix="/api/low-position", tags=["low-position"])

    @router.get("")
    def get_low_position(request: Request) -> Response:
        """个股五态机的低位潜伏观察池（页面 `/low-position` 唯一数据源）。"""
        payload = low_position.build_low_position(request.app.state.repo)
        return _serialized(request, payload)

    return router
