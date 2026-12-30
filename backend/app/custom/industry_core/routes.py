"""行业核心 · 价格纪律 API。"""
from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

from fastapi import APIRouter, Request, Response

from app.api.kline import _client_accepts_gzip
from app.services import industry_core


def _serialized(request: Request, payload: dict) -> Response:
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
    router = APIRouter(prefix="/api/industry-core", tags=["industry-core"])

    @router.get("")
    def get_industry_core(request: Request) -> Response:
        """全行业核心 + 三档价格带 + 条件清单（只读盘后快照）。"""
        data_dir = Path(request.app.state.repo.store.data_dir)
        payload = industry_core.load_snapshot(
            data_dir, industry_core.progress_as_of(data_dir),
        )
        return _serialized(request, payload)

    return router
