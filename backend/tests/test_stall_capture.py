"""卡顿现场捕获：能落盘、有限速、不反过来伤业务。"""
from __future__ import annotations

from app import stall_capture


def test_capture_writes_all_thread_stacks(tmp_path) -> None:
    stall_capture.configure(tmp_path)
    try:
        path = stall_capture.capture("unit test", extra={"n": 1})
        assert path is not None and path.is_file()
        text = path.read_text(encoding="utf-8")
        assert "reason: unit test" in text
        assert "# n: 1" in text
        # faulthandler 的栈里至少要有当前线程这一帧
        assert "File \"" in text
        assert stall_capture.stats()["written"] >= 1
    finally:
        stall_capture.configure(None)


def test_capture_is_rate_limited(tmp_path) -> None:
    """冻结时探针每 30s 超时一次, 但同一次冻结里不许连着写十几份。"""
    stall_capture.configure(tmp_path)
    try:
        first = stall_capture.capture("a")
        second = stall_capture.capture("b")
        assert first is not None
        assert second is None
    finally:
        stall_capture.configure(None)


def test_capture_prunes_old_files(tmp_path) -> None:
    stall_capture.configure(tmp_path)
    try:
        for i in range(stall_capture._KEEP_FILES + 5):
            (tmp_path / f"stall-2026010{i:02d}-000000.txt").write_text("x", encoding="utf-8")
        stall_capture.capture("prune")
        kept = sorted(tmp_path.glob("stall-*.txt"))
        assert len(kept) <= stall_capture._KEEP_FILES
        # 保留的是最新的, 最早的那批被清掉
        assert not (tmp_path / "stall-202601000-000000.txt").exists()
    finally:
        stall_capture.configure(None)


def test_capture_never_raises(monkeypatch, tmp_path) -> None:
    """诊断路径失败绝不能把调用方（看门狗）弄崩。"""

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(stall_capture.faulthandler, "dump_traceback", boom)
    stall_capture.configure(tmp_path)
    try:
        assert stall_capture.capture("disk full test") is None
    finally:
        stall_capture.configure(None)
