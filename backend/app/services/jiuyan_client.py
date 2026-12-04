"""韭研公社（jiuyangongshe.com）—— 「异动解析」接口客户端。

为什么要这一层：同花顺涨停池（2025-11-19 起）与 Tushare（2023-11-01 起）之外的
历史涨停原因只剩平台自己的编辑内容。韭研的「异动」每天由人工/AI 解析，且**不需要
付费账号的接口权限**，只要一个登录态。

实测（2026-12-04）：

| 域名 | 带签名 | 结果 |
|---|---|---|
| `web-api.jiuyangongshe.com` | ✅ | `errCode 110 token无效` |
| `app.jiuyangongshe.com` | ✅ | **`errCode 1 登录失效`** |

同一个签名在 app 域名走到「检查登录」，在 web-api 域名被判 token 无效 ——
**两个域名用两套签名**。所以固定走 `app` 域名：它的签名已经验证通过，
只差 `SESSION` cookie。

签名不是用户凭证，是防重放：
    token = md5("Uu0KfOB8iUP69d3c:" + 13 位毫秒时间戳)
真正的身份凭证是 Cookie 里的 `SESSION`（网页登录后由服务端下发）。

口径警告：这里是「异动解析」（板块 → 个股），**不是**同花顺那种「涨停原因」。
一只票一天可能出现在多个板块，也可能涨停但无异动。映射到涨停池必须显式择一，
不能直接当 reason 用 —— 见 `_backfill_limit_up_pool_jiuyan.py`。

使用边界：站点明示「内容全由人工编写…禁止商业转载」。本模块只用于个人研究，
回填时强制 sleep，不做并发。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

import httpx

BASE_URL = "https://app.jiuyangongshe.com/jystock-app/"

#: 签名盐（前端固定常量，不是密钥；只用于防重放，不含用户信息）。
SIGN_SALT = "Uu0KfOB8iUP69d3c"

#: 服务端错误码。1 = 登录失效（SESSION 缺失/过期）；110 = 签名不通过；9 = 繁忙。
CODE_NO_SESSION = "1"
CODE_BAD_TOKEN = "110"
CODE_BUSY = "9"

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Origin": "https://www.jiuyangongshe.com",
    "Referer": "https://www.jiuyangongshe.com/",
    "Content-Type": "application/json",
    "platform": "3",
}


class JiuyanError(RuntimeError):
    def __init__(
        self, message: str, *, no_session: bool = False,
        bad_token: bool = False, busy: bool = False,
    ):
        super().__init__(message)
        self.no_session = no_session
        self.bad_token = bad_token
        self.busy = busy


def sign(timestamp: str) -> str:
    """md5(盐 + ":" + 毫秒时间戳)。抽成函数是为了能用固定时间戳做测试。"""
    return hashlib.md5(f"{SIGN_SALT}:{timestamp}".encode()).hexdigest()


def resolve_session(data_dir: Path | None = None) -> str | None:
    """环境变量 `JIUYAN_SESSION` 优先，其次 secrets.json 的 `jiuyan_session`。"""
    env = os.environ.get("JIUYAN_SESSION", "").strip()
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
    value = payload.get("jiuyan_session") if isinstance(payload, dict) else None
    return str(value).strip() or None if value else None


def call(path: str, payload: dict, *, session: str, timeout: float = 20.0) -> dict:
    """POST 一个接口，返回 `data` 容器。`errCode` 非 0 一律抛。"""
    url = BASE_URL + path.lstrip("/")
    stamp = str(int(time.time() * 1000))
    headers = {
        **_HEADERS,
        "timestamp": stamp,
        "token": sign(stamp),
        "Cookie": f"SESSION={session}",
    }
    try:
        resp = httpx.post(url, json=payload, headers=headers, timeout=timeout)
    except httpx.HTTPError as e:
        raise JiuyanError(f"{path} 网络失败: {e}") from e
    if resp.status_code != 200:
        raise JiuyanError(f"{path} HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        body = resp.json()
    except ValueError as e:
        raise JiuyanError(f"{path} 返回非 JSON: {resp.text[:200]}") from e

    code = body.get("errCode")
    if str(code) in {"0", "None"} and body.get("data") is not None:
        data = body["data"]
        return data if isinstance(data, dict) else {"items": data}
    msg = str(body.get("msg") or "unknown")
    raise JiuyanError(
        f"{path} errCode={code}: {msg}",
        no_session=str(code) == CODE_NO_SESSION,
        bad_token=str(code) == CODE_BAD_TOKEN,
        busy=str(code) == CODE_BUSY,
    )


def action_field(trade_date: str, *, session: str, pc: int = 1) -> dict:
    """当日「异动板块」字段列表（action_field_id → 板块名/描述）。

    `trade_date` 用 `YYYY-MM-DD`（网页端格式，与 Tushare 的 `YYYYMMDD` 不同）。
    """
    return call("api/v1/action/field", {"date": trade_date, "pc": pc}, session=session)


def action_list(field_id: object, *, session: str, pc: int = 1) -> dict:
    """某个异动板块下的个股明细（含涨停原因）。

    field_id 的类型（int 还是 str）由 `action_field` 的返回决定，这里原样透传，
    不假设 —— 传错类型服务端会返回空列表，那种失败最难查。
    """
    return call("api/v1/action/list", {"action_field_id": field_id, "pc": pc}, session=session)
