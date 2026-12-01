"""`scripts/ops/maintenance_probe.py` 的纯逻辑不变量。

探针是容器外唯一能发现「app 挂了」的机制, 但它不 import 后端、不触网, 所以只测
纯函数: UTC 触发点换算、消息收敛、企微 URL 归一、飞书签名。签名对齐
`webhook_adapter._gen_sign`, 改任何一边都要连这里一起改。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "ops"))

import maintenance_probe as mp  # noqa: E402


def test_next_run_within_same_day():
    # 20:00 北京时间 = 12:00 UTC, 下一次 21:30 北京时间 = 13:30 UTC 当天
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    assert mp.next_run(now, "21:30") == datetime(2026, 12, 1, 13, 30, tzinfo=timezone.utc)


def test_next_run_rolls_to_next_day():
    # 22:00 北京时间 = 14:00 UTC, 已过 21:30, 滚到次日 13:30 UTC
    now = datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)
    assert mp.next_run(now, "21:30") == datetime(2026, 12, 2, 13, 30, tzinfo=timezone.utc)


def test_next_run_exact_boundary_rolls_forward():
    now = datetime(2026, 12, 1, 13, 30, tzinfo=timezone.utc)
    assert mp.next_run(now, "21:30") == datetime(2026, 12, 2, 13, 30, tzinfo=timezone.utc)


def test_build_message_clean():
    alert = {"as_of": "2026-12-01", "prev_session": "2026-11-28",
             "breaches": {"red": [], "cap": [], "unregistered": [], "holed": []},
             "tally": {"红": 0, "绿": 44}}
    msg = mp.build_message(alert)
    assert "体检通过" in msg
    assert "红" not in msg.split("：")[0] or "红 0" not in msg


def test_build_message_lists_breaches():
    alert = {"as_of": "2026-12-01", "prev_session": "2026-11-28",
             "breaches": {"red": ["龙虎榜"], "cap": ["回测矩阵"], "unregistered": [],
                          "holed": ["五档盘口"]},
             "tally": {"红": 1}}
    msg = mp.build_message(alert)
    assert "红 1：龙虎榜" in msg
    assert "容量越界 1：回测矩阵" in msg
    assert "有洞 1：五档盘口" in msg


def test_feishu_sign_matches_webhook_adapter():
    # 与 backend webhook_adapter._gen_sign 同一条算法: HmacSHA256(timestamp\nsecret) → b64
    ts, secret = "1700000000", "s3cret"
    expected = base64.b64encode(
        hmac.new(f"{ts}\n{secret}".encode(), digestmod=hashlib.sha256).digest()
    ).decode()
    assert mp._feishu_sign(ts, secret) == expected


def test_normalize_wecom_url():
    key = "12345678-1234-1234-1234-1234567890ab"
    full = f"{mp.WECOM_HOOK_PREFIX}?key={key}"
    assert mp._normalize_wecom_url(key) == full
    assert mp._normalize_wecom_url(full) == full
    assert mp._normalize_wecom_url("short") == ""
    assert mp._normalize_wecom_url("") == ""
