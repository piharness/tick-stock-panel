"""北交所 30cm 涨停 —— 独立裁决页 API。

对外路径：

  GET /api/bj30        三档涨停对照 + 30cm 长尾分布 + 每日序列

页面 `/bj30` 的唯一数据源。从 playbook 第三张卡升格而来，核心是**对照系**：
30cm 的「次日 +1.43%」只有跟 10cm/20cm 同口径比，才能看见它中位数是 0、
胜率 49.7%——「套利洼地」这个说法不成立。
"""
from __future__ import annotations

import hashlib
from datetime import date as date_cls

from fastapi import APIRouter, Query, Request, Response

from app.api.kline import _client_accepts_gzip
from app.services import bj30

router = APIRouter(prefix="/api/bj30", tags=["bj30"])


def _data_dir(request: Request):
    return request.app.state.repo.store.data_dir


@router.get("")
def get_bj30(
    request: Request,
    as_of: str | None = Query(default=None, description="交易日（YYYY-MM-DD），默认取最新"),
):
    target = date_cls.fromisoformat(as_of) if as_of else None
    raw, packed = bj30.get_bj30_serialized(_data_dir(request), target)
    etag = '"' + hashlib.blake2b(packed, digest_size=12).hexdigest() + '"'
    headers = {
        "ETag": etag,
        "Cache-Control": "public, max-age=60, must-revalidate",
        "Vary": "Accept-Encoding",
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    if _client_accepts_gzip(request):
        return Response(content=packed, media_type="application/json", headers={**headers, "Content-Encoding": "gzip"})
    return Response(content=raw, media_type="application/json", headers=headers)
