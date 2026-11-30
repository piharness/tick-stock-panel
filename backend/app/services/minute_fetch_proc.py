"""把自定义源的全量分钟取数放到子进程 —— 让原生传输层冻不住 API。

## 为什么必须出进程 (2026-11-13 实测)

`minute_refresh` 打开后 8 秒内整个 HTTP 面超时（`/` 静态页也超时，容器内 urllib
同样超时），日志时间戳停住，只有 SDK 自己的线程还在打 `[W] hq`。同一轮取数
（472 只）单独耗时 **134.8s**。A/B：

| 跑在哪 | API 响应 |
|---|---|
| 主进程内（minute_refresh 开启） | 8s 内全部超时 |
| 独立进程（`docker exec`） | 全程 0.094s，100s 无波动 |

即「整段原生调用期间解释器不可用」。无论根因是 PyO3 未 `allow_threads`（持 GIL）
还是原生层阻塞，唯一稳的隔离手段都是进程边界 —— 线程做不到。

## 2026-11-30：盘后 sync_minute 走同一条路（同一个病）

盘后 `sync_minute` 一直是在 API 进程内调自定义源取数的，只是没人把两件事连起来。
量化后形状完全吻合（容器内，同一份代码、同一天数据，250 只/块的 A/B）：

| 取数跑在 | fetch | 5ms 心跳次数 | 最大停摆 | >200ms 停摆 |
|---|---|---|---|---|
| 主进程内 | 75.5s | **959** | 4492ms | **119** |
| 子进程 | 72.0s | **14137** | 9ms | **0** |

75s 内心跳只跑到 959 次（应约 15000 次）⇒ 解释器可用率约 **6%**，且持续整段。
这不是「慢一点」，是「几乎不可用」：任何要拿 GIL 的 Python 工作（序列化 JSON、
pydantic、polars 组装）都被压到十几分之一，于是连纯内存端点也排队 —— 账本里
15:58 起每 ~72s 一批、每批 61–76s 的冻结，正是 250 只一块的取数时长。

## 边界怎么切

**子进程只取数，不落盘。** 落盘仍由主进程在 `repo._write_lock` 下做：
`minute_refresh` 里写明「无互斥的两个写者并发替换同一分区时, 后写者以过期基底
覆盖丢整批行」——`threading.Lock` 跨进程无效，把写也搬出去就等于把这个洞打开。

取数结果经 IPC 用 Arrow IPC 传回（一轮 4 万行、7 列，几 MB）。

## 进度与错误

子进程每完成一只回一条 `{"type": "progress"}`，父进程在等待循环里转发给
`on_progress` —— 否则一次取数 75s 内既无进度也不可取消。终态是
`{"type": "final"}`，只有它会被当成结果。

`propagate_provider_error=True` 时，子进程报的 `ProviderRequestError`（凭据/
额度/权限）在父进程重抛：盘后同步必须把「源不可用」记成失败，不能伪装成
「今天没数据」。盘中刷新不传该参数，保持「空轮 + 告警」语义。

## 超时

原生调用没有超时语义，父进程必须自己兜。超时 → terminate 子进程并按空轮处理
（调用方已有空轮计数与告警），绝不无限等。

## 调用方的两个约束

1. **脚本必须有 `if __name__ == "__main__"` 守卫**。`spawn` 会在子进程里重新导入
   主模块；没有守卫的脚本会在每个子进程里再跑一遍主逻辑（2026-11-30 实测：
   6 块并发变成递归 spawn，42 秒后全部 "no payload"）。服务进程（uvicorn）本身
   是守卫过的，只有 analysis/ 下的一次性脚本会踩。
2. **并发只加在取数侧**。`fetch_via_child` 可从多个线程同时调用（每块各自一个
   子进程、各自一条管道）；落盘仍必须回到单一线程，见 `kline_sync.
   _fetch_and_persist_chunks_parallel`。
"""
from __future__ import annotations

import contextlib
import io
import logging
import multiprocessing as mp
import threading
import time
from collections.abc import Callable
from typing import Any

import polars as pl

logger = logging.getLogger(__name__)

#: 单轮取数上限 (秒)。实测 (2026-11-13):
#:   09:xx 一批 472 只 = 135s;  14:2x 一批 50 只 = 21.5s (≈430ms/只)
#: tdx 的 `get_intraday_batch` 每轮只取 `_SCAN_BATCH=500` 只并推进游标,
#: 因此单次调用的规模是 500 只、按当前速度约 215s —— 300s 只剩 1.4 倍余量,
#: 实测两次都在 300s 被杀、整轮 0 行。取 600s ≈ 2.8 倍余量。
FETCH_TIMEOUT_S = 600.0

#: 子进程启动 + 原生库加载的宽限。
_STARTUP_GRACE_S = 60.0


def encode_frame(df: pl.DataFrame | None) -> bytes:
    """取数结果 → Arrow IPC 字节 (子进程侧)。"""
    buf = io.BytesIO()
    (df if df is not None else pl.DataFrame()).write_ipc(buf)
    return buf.getvalue()


def decode_payload(payload: dict[str, Any] | None) -> tuple[pl.DataFrame, int]:
    """子进程回传 → (df, requests)。失败/损坏一律退回空帧。"""
    if not payload or not payload.get("ok"):
        return pl.DataFrame(), 0
    try:
        return pl.read_ipc(io.BytesIO(payload["ipc"])), int(payload.get("requests") or 0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("分钟取数子进程回传解码失败: %s", exc)
        return pl.DataFrame(), 0


def _minute_window(
    kline_sync,
    symbols: list[str],
    extra: dict[str, Any],
    progress: Callable[[int, int], None],
) -> tuple[pl.DataFrame, int]:
    """盘后窗口取数: 与父进程原先的 `_try_custom_minute` 调用逐参数等价。

    只差一件事 —— 它跑在子进程里。时间窗用 ISO 字符串过 IPC, 保留时区偏移,
    provider 侧 `_naive_bj` 的换算口径不受影响。
    """
    from datetime import datetime

    def _dt(key: str) -> datetime | None:
        raw = extra.get(key)
        return datetime.fromisoformat(raw) if raw else None

    total_box = {"n": 0}

    def _on_chunk(cur: int, total: int, _seg: str | None = None) -> None:
        total_box["n"] = max(total_box["n"], int(total or 0))
        progress(cur, total)

    df, fallback = kline_sync._try_custom_minute(
        symbols,
        start_time=_dt("start"),
        end_time=_dt("end"),
        asset_type=str(extra.get("asset_type") or "stock"),
        freq=str(extra.get("freq") or "1m"),
        on_chunk_done=_on_chunk,
    )
    if fallback:
        raise RuntimeError("minute_window 收到 TickFlow fallback; 父进程应已按生效源判定")
    return (df if df is not None else pl.DataFrame()), (total_box["n"] or len(symbols))


def _child_fetch(
    conn,
    kind: str,
    provider_name: str,
    symbols: list[str] | None,
    extra: dict[str, Any] | None = None,
) -> None:
    """子进程入口: 只调用 provider, 不碰仓库、不落盘。"""
    send_lock = threading.Lock()

    def _final(payload: dict[str, Any]) -> None:
        with send_lock:
            conn.send({"type": "final", **payload})

    def _progress(cur: int, total: int) -> None:
        # provider 的并行路径会从多个工作线程回调, 管道必须串行写
        with send_lock, contextlib.suppress(Exception):  # 管道已断时不再二次抛错
            conn.send({"type": "progress", "cur": int(cur or 0), "total": int(total or 0)})

    try:
        from app.data_providers.base import ProviderRequestError
        from app.services import kline_sync

        extra = extra or {}
        if kind == "minute_window":
            df, requests = _minute_window(kline_sync, symbols or [], extra, _progress)
        elif kind == "custom_latest":
            provider, _use_tickflow, err = kline_sync._resolve_full_minute_provider(provider_name)
            if provider is None or err is not None:
                _final({"ok": False, "error": f"provider unavailable: {err}"})
                return
            result = kline_sync.fetch_intraday_custom_latest(provider, provider_name)
            if result is None:
                _final({"ok": False, "error": "increment unsupported"})
                return
            df, requests = result
        elif kind == "custom_batch":
            provider, _use_tickflow, err = kline_sync._resolve_full_minute_provider(provider_name)
            if provider is None or err is not None:
                _final({"ok": False, "error": f"provider unavailable: {err}"})
                return
            df, requests = kline_sync.fetch_intraday_custom_batch(
                provider, provider_name, symbols or [],
            )
        else:
            _final({"ok": False, "error": f"unknown kind: {kind}"})
            return

        _final({"ok": True, "requests": int(requests), "ipc": encode_frame(df)})
    except ProviderRequestError as exc:
        # 凭据/额度/权限: 父进程要按失败处理, 不能伪装成「今天没数据」
        _final({
            "ok": False,
            "error_type": "ProviderRequestError",
            "error": str(exc)[:200],
        })
    except BaseException as exc:  # noqa: BLE001 — 原生 panic 是 BaseException 子类
        with contextlib.suppress(Exception):  # 管道已断时不再二次抛错
            _final({
                "ok": False,
                "error_type": type(exc).__name__,
                "error": f"{type(exc).__name__}: {str(exc)[:200]}",
            })
    finally:
        with contextlib.suppress(Exception):
            conn.close()


def _outcome(
    payload: dict[str, Any] | None,
    *,
    kind: str,
    provider_name: str,
    started: float,
    propagate_provider_error: bool,
) -> tuple[pl.DataFrame, int]:
    """子进程终态 → (df, requests); 失败按调用方语义决定「空轮」还是「抛」。"""
    if not payload or not payload.get("ok"):
        if propagate_provider_error and (payload or {}).get("error_type") == "ProviderRequestError":
            from app.data_providers.base import ProviderRequestError

            raise ProviderRequestError(str((payload or {}).get("error") or "数据源请求被拒绝"))
        logger.warning(
            "分钟取数子进程失败 (kind=%s, provider=%s, %.1fs): %s",
            kind, provider_name, time.monotonic() - started,
            (payload or {}).get("error", "no payload"),
        )
        return pl.DataFrame(), 0
    return decode_payload(payload)


def fetch_via_child(
    kind: str,
    provider_name: str,
    symbols: list[str] | None = None,
    *,
    extra: dict[str, Any] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    timeout_s: float = FETCH_TIMEOUT_S,
    propagate_provider_error: bool = False,
) -> tuple[pl.DataFrame, int]:
    """在子进程里跑一次取数, 返回 (df, requests)。失败/超时返回空帧。

    失败默认不抛: 调用方（`MinuteRefreshService._round`）已有「空轮计数 + 告警」的
    语义, 这里抛错只会把一次网络抖动升级成服务异常。盘后同步例外 —— 传
    `propagate_provider_error=True` 让「源不可用」照旧记成任务失败。

    on_progress: 子进程每完成一只回调一次, 供调用方做心跳与取消检查
    （一次 250 只的取数要 75s, 没有它这段时间不可中断）。
    """
    context = mp.get_context("spawn")
    parent_conn, child_conn = context.Pipe(duplex=False)
    process = context.Process(
        target=_child_fetch,
        args=(child_conn, kind, provider_name, symbols, extra),
        daemon=True,
    )
    started = time.monotonic()
    try:
        process.start()
    except BaseException:
        parent_conn.close()
        child_conn.close()
        raise

    payload: dict[str, Any] | None = None
    try:
        child_conn.close()  # 父进程不持写端, 子进程退出时 poll 才会返回
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if parent_conn.poll(0.2):
                try:
                    msg = parent_conn.recv()
                except EOFError:
                    break
                if msg.get("type") == "final":
                    payload = msg
                    break
                if on_progress is not None:
                    on_progress(int(msg.get("cur") or 0), int(msg.get("total") or 0))
                continue
            if not process.is_alive():
                break
        if payload is None:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5.0)
                logger.warning(
                    "分钟取数子进程超时 %.0fs (kind=%s, provider=%s), 已终止并按空轮处理",
                    timeout_s, kind, provider_name,
                )
                return pl.DataFrame(), 0
            process.join(timeout=5.0)
            # 终态可能在最后一次 poll 之后才落进管道
            if parent_conn.poll(0.5):
                try:
                    late = parent_conn.recv()
                except EOFError:
                    late = None
                if late and late.get("type") == "final":
                    payload = late
    except (EOFError, OSError) as exc:
        logger.warning("分钟取数子进程通信失败 (kind=%s): %s", kind, exc)
        return pl.DataFrame(), 0
    finally:
        parent_conn.close()
        if process.is_alive():
            process.terminate()

    if not payload or not payload.get("ok"):
        return _outcome(
            payload, kind=kind, provider_name=provider_name, started=started,
            propagate_provider_error=propagate_provider_error,
        )

    return decode_payload(payload)
