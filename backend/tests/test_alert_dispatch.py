"""`alert_store` 离屏分发器的不变量。

分发的唯一入口是 `notify=True`（生产者显式 opt-in），而不是按 severity 一刀切 ——
监控规则/模拟盘成交已有各自的 webhook 路径，一刀切会二次推送。这几条测试钉住：
1. 只有 notify 事件被推送，非 notify 事件静默跳过；
2. 无 webhook 配置时不投递；
3. 同 (source, type, symbol) 在去重窗口内只投一次；
4. `_maybe_dispatch` 在无 notify 事件时不提交线程池任务。
"""
from __future__ import annotations

import pytest

from app.services import alert_store

FEISHU_URL = "https://open.feishu.cn/open-apis/bot/v2/hook/test-hook"


@pytest.fixture(autouse=True)
def _reset_dispatch_state():
    alert_store._last_dispatch.clear()
    yield
    alert_store._last_dispatch.clear()


def _patch_channels(monkeypatch, feishu_url=FEISHU_URL):
    """把三个 webhook 渠道都设成「仅飞书已配置」, 并抓取 send_feishu 调用。"""
    monkeypatch.setattr("app.services.preferences.get_feishu_webhook_url", lambda: feishu_url)
    monkeypatch.setattr("app.services.preferences.get_feishu_webhook_secret", lambda: "")
    monkeypatch.setattr("app.services.preferences.get_wecom_webhook_url", lambda: "")
    monkeypatch.setattr("app.services.preferences.get_custom_webhook_url", lambda: "")
    calls: list[tuple] = []
    monkeypatch.setattr(
        "app.services.webhook_adapter.send_feishu", lambda *a, **k: calls.append(a))
    return calls


def test_dispatch_only_pushes_notify_events(monkeypatch):
    calls = _patch_channels(monkeypatch)
    events = [
        {"source": "dragon_tiger", "type": "pull_miss", "notify": True, "message": "缺一天"},
        {"source": "monitor", "type": "warn", "severity": "warning", "message": "不该推"},
    ]
    alert_store._dispatch(events)
    assert len(calls) == 1
    url, title, body, secret = calls[0]
    assert url == FEISHU_URL
    assert "dragon_tiger" in title
    assert body == "缺一天"


def test_dispatch_skips_when_no_channel(monkeypatch):
    calls = _patch_channels(monkeypatch, feishu_url="")
    alert_store._dispatch([{"source": "x", "type": "y", "notify": True, "message": "m"}])
    assert calls == []


def test_dispatch_dedups_same_source_type_symbol(monkeypatch):
    calls = _patch_channels(monkeypatch)
    ev = {"source": "dragon_tiger", "type": "pull_miss", "symbol": "", "notify": True,
          "message": "m"}
    alert_store._dispatch([dict(ev), dict(ev)])
    assert len(calls) == 1

    # 不同 symbol 是不同告警, 不该被并掉
    other = dict(ev, symbol="600000.SH")
    alert_store._dispatch([other])
    assert len(calls) == 2


def test_maybe_dispatch_skips_when_no_notify(monkeypatch):
    class _FakeExec:
        def __init__(self):
            self.submitted = []

        def submit(self, fn, *args, **kwargs):
            self.submitted.append((fn, args))

    fake = _FakeExec()
    monkeypatch.setattr(alert_store, "_DISPATCH_EXECUTOR", fake)

    alert_store._maybe_dispatch([{"source": "x", "type": "y", "severity": "warning"}])
    assert fake.submitted == []

    alert_store._maybe_dispatch([{"source": "x", "type": "y", "notify": True}])
    assert len(fake.submitted) == 1
