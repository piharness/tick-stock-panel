"""韭研异动接口：签名、错误分类、cookie 解析。

最有价值的一条断言是 `test_sign_matches_live_request`：那个 md5 是 2026-12-04
真实请求里服务端接受过的值（`app.jiuyangongshe.com` 返回「登录失效」而不是
「token无效」，说明签名通过了）。它把「算法是否被接受」钉成回归测试。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.services import jiuyan_client as jy


def test_sign_matches_live_request():
    """固定时间戳 → 固定签名。这个值来自真实请求，服务端认过。"""
    assert jy.sign("1796365999189") == "b2a92c0fb7aa2d278e1e52f7c42a7ab2"


def test_sign_changes_with_timestamp():
    """签名必须随毫秒变化，否则防重放失效。"""
    assert jy.sign("1796365999189") != jy.sign("1796365999190")


def test_resolve_session_env_wins(monkeypatch, tmp_path: Path):
    (tmp_path / "user_data").mkdir()
    (tmp_path / "user_data" / "secrets.json").write_text(
        '{"jiuyan_session": "file-session"}', encoding="utf-8"
    )
    monkeypatch.delenv("JIUYAN_SESSION", raising=False)
    assert jy.resolve_session(tmp_path) == "file-session"
    monkeypatch.setenv("JIUYAN_SESSION", "env-session")
    assert jy.resolve_session(tmp_path) == "env-session"


def test_resolve_session_missing_file(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("JIUYAN_SESSION", raising=False)
    assert jy.resolve_session(tmp_path) is None
    assert jy.resolve_session(None) is None


class _Resp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def json(self):
        return self._payload


def test_call_classifies_login_expired(monkeypatch):
    """SESSION 过期与签名错误必须分开：前者换 cookie，后者查算法。"""
    monkeypatch.setattr(jy.httpx, "post", lambda *a, **k: _Resp(
        {"errCode": 1, "msg": "登录失效", "data": {}}
    ))
    with pytest.raises(jy.JiuyanError) as ei:
        jy.call("api/v1/action/field", {}, session="stale")
    assert ei.value.no_session is True
    assert ei.value.bad_token is False


def test_call_classifies_bad_token(monkeypatch):
    monkeypatch.setattr(jy.httpx, "post", lambda *a, **k: _Resp(
        {"errCode": "110", "msg": "token无效，请重试"}
    ))
    with pytest.raises(jy.JiuyanError) as ei:
        jy.call("api/v1/action/field", {}, session="x")
    assert ei.value.bad_token is True


def test_call_sends_signed_headers(monkeypatch):
    """三个头缺一不可：timestamp / token / Cookie。"""
    seen = {}

    def _post(url, json=None, headers=None, timeout=None):
        seen.update(url=url, headers=headers or {}, body=json)
        return _Resp({"errCode": 0, "data": {"ok": 1}})

    monkeypatch.setattr(jy.httpx, "post", _post)
    out = jy.call("api/v1/action/field", {"date": "2024-12-02"}, session="sess-1")
    assert out == {"ok": 1}
    h = seen["headers"]
    assert h["Cookie"] == "SESSION=sess-1"
    assert h["platform"] == "3"
    assert len(h["timestamp"]) == 13
    assert h["token"] == jy.sign(h["timestamp"])
    assert seen["url"].endswith("app.jiuyangongshe.com/jystock-app/api/v1/action/field")


def test_call_wraps_list_data(monkeypatch):
    """data 是数组时包成 {"items": [...]}，调用方不需要判断两种形态。"""
    monkeypatch.setattr(jy.httpx, "post", lambda *a, **k: _Resp(
        {"errCode": 0, "data": [{"a": 1}]}
    ))
    assert jy.call("api/v1/action/list", {}, session="s") == {"items": [{"a": 1}]}
