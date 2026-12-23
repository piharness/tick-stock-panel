"""短线雷达 API —— 全市场博弈角色主场分类 + 属性标签过滤。

对外路径（2026-11-22 更名）：

  GET /api/shortline-radar          主场分类 + 位次标签 + 属性标签
  GET /api/shortline-radar/levels   全部定义与切分规则（前端渲染图例，避免两套口径）

`/api/citizenship` 是旧路径（页面曾叫「市场公民」），保留为**隐藏别名**：
老脚本与书签不 404，但不出现在 OpenAPI 里，新代码只认新路径。

计算内核仍在 `app.services.citizenship`（历史模块名：6 个分析脚本与两篇冻结
研究直接引用它，改模块名会改写研究 provenance）。本层只做参数校验与响应映射。
"""
from __future__ import annotations

import hashlib
from datetime import date as date_cls

from fastapi import APIRouter, HTTPException, Query, Request, Response

from app.api.kline import _client_accepts_gzip
from app.services import citizenship, shortline_audit, shortline_field

router = APIRouter(prefix="/api/shortline-radar", tags=["shortline-radar"])
legacy_router = APIRouter(prefix="/api/citizenship", include_in_schema=False)


def _data_dir(request: Request):
    return request.app.state.repo.store.data_dir


def _parse_date(value: str | None) -> date_cls | None:
    if not value:
        return None
    try:
        return date_cls.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(400, f"as_of 格式应为 YYYY-MM-DD，收到: {value}") from exc


def _radar_response(request: Request, as_of: str | None) -> Response:
    """预序列化 + 按客户端能力选压缩形态 + 条件请求。

    载荷是**全市场 ~5000 只**的分类结果（实测 5.2MB → gzip 1.1MB）。dict 缓存
    命中后计算是 0ms，但每次请求仍要 dumps 84ms + gzip 68ms；这一段已经由
    `citizenship.get_citizenship_serialized` 按 (data_dir, as_of) 缓存住，
    这里只做「选哪一份字节」。

    不返回 dict 让 FastAPI 再序列化一遍：那会把刚省掉的 84ms 又付回去。
    """
    target = _parse_date(as_of)
    raw, packed = citizenship.get_citizenship_serialized(_data_dir(request), target)
    return _serialized_response(request, raw, packed)


def _serialized_response(request: Request, raw: bytes, packed: bytes) -> Response:
    """字节缓存 → ETag/304 或 gzip 直出。两份载荷（全市场/战场）共用这一条出口。

    ETag/304：这份载荷一个交易日内不变，页面刷新没有理由重传。ETag 直接取压缩
    字节的摘要 —— 内容变则标签变，不需要另建版本号。`max-age=60` 让同一分钟内
    的重复打开连 revalidate 都省掉；过期后浏览器带 If-None-Match 回来，
    命中就是 304（0 字节）。
    """
    etag = '"' + hashlib.blake2b(packed, digest_size=12).hexdigest() + '"'
    cache_headers = {
        "ETag": etag,
        "Cache-Control": "public, max-age=60, must-revalidate",
        "Vary": "Accept-Encoding",
    }
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=cache_headers)
    if _client_accepts_gzip(request):
        return Response(
            content=packed,
            media_type="application/json",
            headers={**cache_headers, "Content-Encoding": "gzip"},
        )
    return Response(content=raw, media_type="application/json", headers=cache_headers)


def _etag_matches(header: str | None, etag: str) -> bool:
    """`If-None-Match` 可能是列表、可能带弱校验前缀；只做 RFC 9110 的最小实现。"""
    if not header:
        return False
    for part in header.split(","):
        candidate = part.strip()
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate == etag or candidate == "*":
            return True
    return False


def _battlefield_payload(data_dir, target, depth_svc):
    """读取（或按需构建）战场载荷；页面与后台预热共用同一套五档签名。"""
    sealed_up = None
    if depth_svc is not None:
        latest = shortline_field._resolve(shortline_field._enriched_days(data_dir), target)
        if latest is not None:
            try:
                up_map = depth_svc.get_sealed_map(latest, is_down=False)
                if up_map and depth_svc.is_sealed_ready(latest):
                    sealed_up = {s: v.get("sealed") for s, v in up_map.items()}
            except Exception:  # noqa: BLE001 — 五档修正失败不应让页面 500
                sealed_up = None
    if sealed_up is None:
        # 保持旧调用签名（两参数），兼容已有 monkeypatch/调用方。
        return shortline_field.get_field_serialized(data_dir, target)
    return shortline_field.get_field_serialized(data_dir, target, sealed_up=sealed_up)


def prewarm_battlefield(data_dir, depth_svc=None) -> None:
    """后台预热战场缓存，签名与持相同 depth_svc 状态的页面请求一致。"""
    _battlefield_payload(data_dir, None, depth_svc)


@router.get("")
def get_shortline_radar(
    request: Request,
    as_of: str | None = Query(default=None, description="交易日（YYYY-MM-DD），默认取最新"),
):
    return _radar_response(request, as_of)


@router.get("/battlefield")
def get_battlefield(
    request: Request,
    as_of: str | None = Query(default=None, description="交易日（YYYY-MM-DD），默认取最新"),
):
    """当日「题材战场」视图 —— 页面 `/shortline-radar` 的唯一数据源。

    与 `/api/shortline-radar`（全市场属性标签）是**两套口径**：那份回答「每只票是
    什么」，这份回答「钱在哪条题材里打」。页面只读这一份，旧路径留给研究脚本与
    历史书签。
    """
    data_dir = _data_dir(request)
    target = _parse_date(as_of)
    # 五档 sealed 修正: 盘中 depth_service 内存缓存优先（与看板/连梯同源），
    # 无注入时 shortline_field 回退读已落盘 depth5 parquet；都没有则口径不变。
    depth_svc = getattr(request.app.state, "depth_service", None)
    raw, packed = _battlefield_payload(data_dir, target, depth_svc)
    return _serialized_response(request, raw, packed)


@router.get("/levels")
def get_levels():
    """全部定义与切分规则。前端据此渲染图例，避免「页面写死一套、后端一套」。

    `levels` 是降级后的位次标签，`arenas` 是页面主轴，`tags` 是可叠加的过滤条件。
    """
    return {
        "arenas": {
            "order": citizenship.ARENA_ORDER,
            "labels": citizenship.ARENA_LABELS,
            "hints": citizenship.ARENA_HINTS,
            "cut": citizenship.ARENA_CUT,
            "risk": citizenship.ARENA_RISK,
        },
        "tags": {
            "order": citizenship.TAG_ORDER,
            "labels": citizenship.TAG_LABELS,
            "hints": citizenship.TAG_HINTS,
            "cut": citizenship.TAG_CUT,
            "whitehorse_rules": citizenship.WHITEHORSE_RULES,
            "risk": citizenship.TAG_RISK,
        },
        "levels": {
            "order": citizenship.LEVEL_ORDER,
            "labels": citizenship.LEVEL_LABELS,
            "hints": citizenship.LEVEL_HINTS,
            "rules": citizenship.LEVEL_RULES,
        },
        "stages": {
            "order": citizenship.STAGE_ORDER,
            "labels": citizenship.STAGE_LABELS,
            "hints": citizenship.STAGE_HINTS,
        },
        "focus": {
            "top_n": citizenship.FOCUS_TOP_N,
            "min_amount": citizenship.FOCUS_MIN_AMOUNT,
            "heat_cut": citizenship.HEAT_CUT,
            "min_listing_days": citizenship.FOCUS_MIN_LISTING_DAYS,
            "min_ret60": citizenship.FOCUS_MIN_RET60,
        },
        # 跨年妖候选池：独立口径，与观察池并列。页面据此渲染条件，不抄第二份常量。
        "cross_year": {
            "price_min": citizenship.CROSS_YEAR_PRICE_MIN,
            "price_max": citizenship.CROSS_YEAR_PRICE_MAX,
            "mcap_min": citizenship.CROSS_YEAR_MCAP_MIN,
            "mcap_max": citizenship.CROSS_YEAR_MCAP_MAX,
            "min_listing_days": citizenship.CROSS_YEAR_MIN_LISTING,
            "ret60_clean": citizenship.CROSS_YEAR_RET60_CLEAN,
            "mem": citizenship.CROSS_YEAR_MEM,
        },
        "risk_flags": {
            "order": citizenship.RISK_ORDER,
            "labels": citizenship.RISK_LABELS,
            "rules": citizenship.RISK_RULES,
        },
        "window_days": citizenship.ARENA_WINDOW,
        "stats_window": citizenship.STATS_WINDOW,
        "market_risk": citizenship.MARKET_RISK,
    }


@router.get("/sort-audit")
def get_sort_audit(request: Request):
    """排序体检产出物（预注册 heat-sort-2026-11-24）。

    只读 `data/shortline/sort_audit.json`，不做任何计算与裁决 —— 裁决按
    `docs/structural-edge/prereg-heat-sort.md` 的冻结判据，在登记满 120 个
    交易日后由人执行。产出物由 17:10/20:10 的定时任务或
    `shortline_audit.rebuild()` 刷新。
    """
    art = shortline_audit.load_artifact(_data_dir(request))
    if art is None:
        raise HTTPException(
            404,
            "还没有排序体检产出物（data/shortline/sort_audit.json 不存在）："
            "等 17:10 定时任务，或手工跑 `shortline_audit.rebuild(data_dir)`",
        )
    return art


# 旧路径：兼容老脚本/书签，不进 OpenAPI。
legacy_router.add_api_route("", get_shortline_radar, methods=["GET"], include_in_schema=False)
legacy_router.add_api_route("/levels", get_levels, methods=["GET"], include_in_schema=False)
legacy_router.add_api_route("/sort-audit", get_sort_audit, methods=["GET"], include_in_schema=False)
