"""卡顿现场捕获：把「整站冻了 60 秒」变成一份可读的线程栈。

为什么不是「等下次 16:00 手工 py-spy」：

2026-11-26 / 11-27 的看门狗日志证明了两件事 —— (1) 冻结期间**事件循环是活的**
（`watchdog probe failed` 的时间戳落在每次批量解锁之前 0.5–1 分钟），所以不是
「循环被同步调用占死」；(2) 冻结会自己结束，长度 15–90s，然后又来一次。
这两条把候选缩小到「进程内某个共享资源被占」（collect 闸 / 全局写锁 / 某段
持锁的 I/O），但**没有一条能指出是哪一段** —— 请求账本只记「多慢」，不记
「卡在哪一行」。

`faulthandler.dump_traceback(all_threads=True)` 能一次拍下所有线程的栈，且不需要
装 py-spy、不需要 attach 权限、不需要人守着 16:00。看门狗本来就会在冻结时
超时（它探测的就是那两条共享路径），所以在那个失败点顺手拍一张，代价是几十毫秒。

读法：谁在 `semaphore.acquire` / `lock.acquire` 上排队 → 被占的是哪个资源；
持有者此刻在做什么（`read_parquet` / `os.replace` / `collect`）→ 是 I/O 慢还是
真死锁。一张栈就能把「猜」变成「看」。

文件落在 `<data_dir>/logs/stalls/stall-YYYYmmdd-HHMMSS.txt`，限速 20s 一次、
保留最近 40 份 —— 冻结期间每 30s 一次的探针不会把磁盘写满。
"""
from __future__ import annotations

import contextlib
import faulthandler
import logging
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: 两次落盘的最小间隔。冻结的典型周期是 45–90s，20s 足够每个周期都留一张。
_MIN_INTERVAL_S = 20.0
#: 保留份数。一份 ~30–120KB，40 份上限 ~5MB。
_KEEP_FILES = 40

_lock = threading.Lock()
_last_at: float | None = None
_written = 0
_dir_override: Path | None = None


def configure(directory: Path | None = None) -> None:
    """测试/诊断用：改写落点并清空限速。生产不需要调用。"""
    global _dir_override, _last_at
    _dir_override = directory
    with _lock:
        _last_at = None


def stall_dir() -> Path:
    if _dir_override is not None:
        return _dir_override
    from app.config import settings

    return Path(settings.data_dir) / "logs" / "stalls"


def _prune(directory: Path) -> None:
    try:
        files = sorted(directory.glob("stall-*.txt"), key=lambda p: p.name)
    except OSError:
        return
    for old in files[: max(0, len(files) - _KEEP_FILES)]:
        with contextlib.suppress(OSError):
            old.unlink()


def capture(reason: str, *, extra: dict[str, Any] | None = None) -> Path | None:
    """拍一张全景栈。限速内返回 None —— 调用方不需要关心成败。"""
    global _last_at, _written
    now = time.monotonic()
    with _lock:
        if _last_at is not None and now - _last_at < _MIN_INTERVAL_S:
            return None
        _last_at = now

    try:
        directory = stall_dir()
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = directory / f"stall-{stamp}.txt"
        # 同一秒内两次（理论上被限速挡住）加后缀避免覆盖
        if path.exists():
            path = directory / f"stall-{stamp}-{int(now * 1000) % 1000:03d}.txt"

        with path.open("w", encoding="utf-8") as fh:
            fh.write(f"# stall capture @ {datetime.now().astimezone().isoformat()}\n")
            fh.write(f"# reason: {reason}\n")
            # 进程自证身份: 同一个 data/logs/stalls/ 既可能收到 uvicorn 的真实冻结,
            # 也可能被测试/脚本误写。argv 一眼就能区分「服务现场」与「pytest 桩」。
            fh.write(f"# pid: {os.getpid()}\n")
            fh.write(f"# argv: {' '.join(sys.argv)[:300]}\n")
            for key, value in (extra or {}).items():
                fh.write(f"# {key}: {value}\n")
            try:
                from app.loop_lag import monitor as loop_lag

                fh.write(f"# loop_lag: {loop_lag.snapshot()}\n")
            except Exception:  # noqa: BLE001 — 诊断信息不许挡住栈
                fh.write("# loop_lag: unavailable\n")
            fh.write(f"# threads: {threading.active_count()}\n")
            # faulthandler 不打线程名, 先自己列一遍 ident → name, 便于对照
            for th in threading.enumerate():
                fh.write(f"#   ident=0x{th.ident:x} name={th.name} daemon={th.daemon}\n")
            fh.write("\n")
            fh.flush()
            faulthandler.dump_traceback(file=fh, all_threads=True)
        _written += 1
        _prune(directory)
        logger.error("stall captured: %s (%s)", path, reason)
        return path
    except Exception as exc:  # noqa: BLE001 — 抓现场失败绝不能反过来影响业务
        logger.warning("stall capture failed (%s): %s", reason, exc)
        return None


def stats() -> dict[str, Any]:
    """给 /health 用：这轮进程拍过几张。"""
    return {"written": _written, "dir": str(stall_dir())}
