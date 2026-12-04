"""Tushare Pro 极简 HTTP 客户端（只为补历史涨停原因，不引入 tushare 包）。

为什么不用官方 SDK：本项目所有数据源都是「runtime: none」的裸 HTTP 插件
（fuyao/tdx/sina 均如此），装一个 20MB 的 SDK 只为调一个接口不划算，而且
SDK 会把超时/重试策略藏起来。协议本身就三行：

    POST http://api.tushare.pro
    {"api_name": "...", "token": "...", "params": {...}, "fields": "..."}
    → {"code": 0, "data": {"fields": [...], "items": [[...], ...]}}

凭证解析顺序：环境变量 `TUSHARE_TOKEN` → `data/user_data/secrets.json: tushare_token`。
后者与 fuyao/tickflow 的存法一致（设置页写这里），换机只需填一次。
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

BASE_URL = "http://api.tushare.pro"

#: Tushare 错误码 → 我们关心的三类。其余一律按「其它错误」抛，保留原始 msg。
CODE_NO_TOKEN = 40101
CODE_NO_PERMISSION = 40001
CODE_RATE_LIMIT = 40203


class TushareError(RuntimeError):
    """接口错误。三个布尔位让调用方能决定「重试 / 换端 / 直接退出」。"""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        no_token: bool = False,
        no_permission: bool = False,
        rate_limited: bool = False,
    ):
        super().__init__(message)
        self.code = code
        self.no_token = no_token
        self.no_permission = no_permission
        self.rate_limited = rate_limited


def resolve_token(data_dir: Path | None = None) -> str | None:
    """环境变量优先，其次 secrets.json。都没有返回 None（不是空串）。"""
    env = os.environ.get("TUSHARE_TOKEN", "").strip()
    if env:
        return env
    if data_dir is None:
        return None
    path = Path(data_dir) / "user_data" / "secrets.json"
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    token = payload.get("tushare_token") if isinstance(payload, dict) else None
    return str(token).strip() or None if token else None


def call(
    api_name: str,
    params: dict,
    *,
    token: str,
    fields: str = "",
    timeout: float = 30.0,
) -> tuple[list[str], list[list]]:
    """调一个接口，返回 (字段名, 行)。任何非 0 code 都抛 TushareError。

    不在这里重试：涨停榜单一天一次调用，失败由回填脚本按日期重试，
    在客户端里重试只会把「积分不足」也重试三遍。
    """
    body = {"api_name": api_name, "token": token, "params": params, "fields": fields}
    try:
        resp = httpx.post(BASE_URL, json=body, timeout=timeout)
    except httpx.HTTPError as e:
        raise TushareError(f"{api_name} 网络失败: {e}") from e

    if resp.status_code != 200:
        raise TushareError(f"{api_name} HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        payload = resp.json()
    except ValueError as e:
        raise TushareError(f"{api_name} 返回非 JSON: {resp.text[:200]}") from e

    code = payload.get("code")
    if code != 0:
        msg = str(payload.get("msg") or "unknown")
        raise TushareError(
            f"{api_name} code={code}: {msg}",
            code=int(code) if isinstance(code, int) else None,
            no_token=code == CODE_NO_TOKEN,
            no_permission=code == CODE_NO_PERMISSION or "权限" in msg or "积分" in msg,
            rate_limited=code == CODE_RATE_LIMIT or "频率" in msg,
        )

    data = payload.get("data") or {}
    return list(data.get("fields") or []), list(data.get("items") or [])


def rows_as_dicts(fields: list[str], items: list[list]) -> list[dict]:
    """把 (fields, items) 摊成 dict 列表。列数与字段数不一致的行直接丢弃 ——
    Tushare 在字段裁剪/接口升级时偶尔会给出短行，静默错位比丢行更贵。"""
    out: list[dict] = []
    width = len(fields)
    for row in items:
        if not isinstance(row, (list, tuple)) or len(row) != width:
            continue
        out.append(dict(zip(fields, row, strict=False)))
    return out
