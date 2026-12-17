"""analysis 子进程资源护栏（2026-12-17 etf_intraday OOM 复盘）。"""
from __future__ import annotations

import sys
from pathlib import Path

from app.services import maintenance


def test_default_memory_limit_is_8_gib(monkeypatch):
    monkeypatch.delenv("TICK_ANALYSIS_MEMORY_LIMIT_GIB", raising=False)
    assert maintenance._analysis_child_memory_limit_bytes() == 8 * 1024 ** 3


def test_memory_limit_env_override_and_disable(monkeypatch):
    monkeypatch.setenv("TICK_ANALYSIS_MEMORY_LIMIT_GIB", "2")
    assert maintenance._analysis_child_memory_limit_bytes() == 2 * 1024 ** 3
    monkeypatch.setenv("TICK_ANALYSIS_MEMORY_LIMIT_GIB", "0")
    assert maintenance._analysis_child_memory_limit_bytes() is None
    monkeypatch.setenv("TICK_ANALYSIS_MEMORY_LIMIT_GIB", "not-a-number")
    assert maintenance._analysis_child_memory_limit_bytes() == 8 * 1024 ** 3


def test_launch_command_wraps_with_rlimit_when_limit_set():
    script = Path("analysis/demo.py")
    limit = 4 * 1024 ** 3
    cmd = maintenance._analysis_launch_command(
        script, ["--print"], memory_limit_bytes=limit,
    )
    assert cmd[:2] == [sys.executable, "-c"]
    assert "RLIMIT_AS" in cmd[2]
    assert f"({limit}, {limit})" in cmd[2]
    assert "os.execv" in cmd[2]
    assert cmd[3:] == [str(script), "--print"]


def test_launch_command_without_limit_is_plain_python():
    script = Path("analysis/demo.py")
    cmd = maintenance._analysis_launch_command(script, None, memory_limit_bytes=None)
    assert cmd == [sys.executable, str(script)]
