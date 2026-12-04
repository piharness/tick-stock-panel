"""套路裁决 API —— 三个当前流行套路的每日滚动读数。

对外路径：

  GET /api/playbook          三个套路的最新读数 + 每日滚动序列

页面 `/playbook` 的唯一数据源。与 `/shortline-radar` 是姊妹页：那份回答「钱在哪」，
这份裁决「被传颂的套路还剩多少 edge」。载荷形状见 `app.services.playbook.build`。
"""
from __future__ import annotations

import hashlib
from datetime import date as date_cls

from fastapi import APIRouter, Query, Request, Response

from app.api.kline import _client_accepts_gzip
from app.services import playbook

router = APIRouter(prefix="/api/playbook", tags=["playbook"])


def _data_dir(request: Request):
    return request.app.state.repo.store.data_dir


def _parse_date(value: str | None) -> date_cls | None:
    if not value:
        return None
    try:
        return date_cls.fromisoformat(value)
    except ValueError:
        return None


@router.get("")
def get_playbook(
    request: Request,
    as_of: str | None = Query(default=None, description="交易日（YYYY-MM-DD），默认取最新"),
):
    """三个套路的裁决读数（滚动）。载荷 gzip 直出 + ETag/304。"""
    target = _parse_date(as_of)
    raw, packed = playbook.get_playbook_serialized(_data_dir(request), target)
    etag = '"' + hashlib.blake2b(packed, digest_size=12).hexdigest() + '"'
    headers = {
        "ETag": etag,
        "Cache-Control": "public, max-age=60, must-revalidate",
        "Vary": "Accept-Encoding",
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    if _client_accepts_gzip(request):
        return Response(
            content=packed,
            media_type="application/json",
            headers={**headers, "Content-Encoding": "gzip"},
        )
    return Response(content=raw, media_type="application/json", headers=headers)
