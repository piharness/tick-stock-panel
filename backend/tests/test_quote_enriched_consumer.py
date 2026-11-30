"""实时链路的三个改动: 指数全量裁剪 / enriched 与监控评估移出轮询线程 / 固定节拍。

背景 (2026-11-30 容器日志实测): 600 只指数的 90 天历史每轮全量重算只留 8 行
(compute_enriched 59,802 行 0.90s vs 404 行 0.03s); enriched 与监控评估同步跑在
轮询线程里, 而周期是 `工作 + sleep(interval)` ⇒ 6s 配置实测 8~18s。
"""
from __future__ import annotations

import itertools
import threading
import time
from datetime import date, timedelta

import polars as pl

from app.indicators import pipeline as pipeline_mod
from app.services.quote_service import QuoteService, _LatestSnapshotWorker
from app.tickflow.repository import DataStore, KlineRepository

TODAY = date(2026, 11, 30)


def _bare_service(repo: KlineRepository | None = None) -> QuoteService:
    """最小实例: 不跑 __init__ (它会读用户 preferences), 只装本文件用到的状态。"""
    svc = QuoteService.__new__(QuoteService)
    svc._repo = repo
    svc._pause_owners = set()
    svc._pause_lock = threading.Lock()
    svc._evaluate_lock = threading.Lock()
    svc._tick_overruns = 0
    svc._tick_overrun_warned_at = 0.0
    return svc


def _daily_rows(symbols: list[str], days: list[date], close: float = 3000.0) -> pl.DataFrame:
    rows = [
        {
            "symbol": sym, "date": d, "open": close, "high": close, "low": close,
            "close": close, "volume": 1000.0, "amount": close * 1000.0, "quote_ts": 0,
        }
        for sym in symbols
        for d in days
    ]
    return pl.DataFrame(rows).with_columns(pl.col("date").cast(pl.Date))


def _enriched_row(symbol: str, close: float, dt: date) -> dict:
    return {
        "symbol": symbol, "date": dt,
        "open": close, "high": close, "low": close, "close": close,
        "volume": 1000, "amount": 10000.0, "quote_ts": 1753700400000,
    }


def _write_index_history(tmp_path, symbols: list[str], days: list[date]) -> KlineRepository:
    repo = KlineRepository(DataStore(tmp_path))
    base = tmp_path / "kline_index_daily"
    frame = _daily_rows(symbols, days)
    for d in days:
        folder = base / f"date={d.isoformat()}"
        folder.mkdir(parents=True, exist_ok=True)
        frame.filter(pl.col("date") == d).write_parquet(folder / "part.parquet")
    return repo


def test_index_full_enriched_only_computes_quoted_symbols(tmp_path, monkeypatch):
    """当日只拉到 1 只指数时, 全量分支不得把 599 只历史都送进 compute_enriched。"""
    history_days = [TODAY - timedelta(days=n) for n in range(1, 91)]
    repo = _write_index_history(tmp_path, ["000001.SH", "399001.SZ", "399006.SZ"], history_days)
    # 盘后管道已写入当日 3 只, 实时只 merge 1 只 —— merge 语义要保住另外两只
    repo.flush_live_enriched_asset("index", pl.DataFrame([
        _enriched_row("000001.SH", 3000.0, TODAY),
        _enriched_row("399001.SZ", 10000.0, TODAY),
        _enriched_row("399006.SZ", 2000.0, TODAY),
    ]))

    seen: list[list[str]] = []
    real = pipeline_mod.compute_enriched

    def _spy(raw, *args, **kwargs):
        seen.append(sorted(raw["symbol"].unique().to_list()))
        return real(raw, *args, **kwargs)

    monkeypatch.setattr(pipeline_mod, "compute_enriched", _spy)

    svc = _bare_service(repo)
    svc._flush_live_enriched(
        _daily_rows(["000001.SH"], [TODAY], close=3010.0),
        None, asset_type="index", merge=True,
    )

    assert seen == [["000001.SH"]], f"compute_enriched 应只收到当日标的, 实际 {seen}"
    merged = pl.read_parquet(
        tmp_path / "kline_index_enriched" / f"date={TODAY.isoformat()}" / "part.parquet"
    )
    assert len(merged) == 3, "merge 分支不得因裁剪标的而截断当日分区"
    assert merged.filter(pl.col("symbol") == "000001.SH")["close"][0] == 3010.0


def test_submit_enriched_without_worker_is_synchronous(tmp_path):
    """未启动消费者 (最小实例/start 之前): 保持原有的同步语义。"""
    svc = _bare_service(KlineRepository(DataStore(tmp_path)))
    calls: list[float] = []
    svc._flush_live_enriched = lambda df, extra, asset_type="stock", merge=False: calls.append(
        float(df["close"][0])
    )

    svc._submit_enriched(_daily_rows(["600000.SH"], [TODAY], close=10.0), None, asset_type="stock")

    assert calls == [10.0]


def test_submit_enriched_coalesces_to_latest_frame(tmp_path):
    """同一资产连投两帧: 只算最新那帧, 中间帧记一次被顶掉。"""
    svc = _bare_service(KlineRepository(DataStore(tmp_path)))
    calls: list[float] = []
    svc._flush_live_enriched = lambda df, extra, asset_type="stock", merge=False: calls.append(
        float(df["close"][0])
    )
    svc._enriched_worker = _LatestSnapshotWorker("t", svc._handle_enriched)

    svc._enriched_worker.submit("stock", (_daily_rows(["600000.SH"], [TODAY], close=10.0), None, False))
    svc._enriched_worker.submit("stock", (_daily_rows(["600000.SH"], [TODAY], close=11.0), None, False))

    assert calls == [], "投递不应同步计算"
    assert svc._drain_enriched() == 1
    assert calls == [11.0], "只应计算最新一帧"
    assert svc._enriched_worker.coalesced == 1


def test_drain_enriched_keeps_pending_while_paused(tmp_path):
    """管道/数据修正期间不算 enriched, 待办留到恢复后 (与取数同一守卫)。"""
    svc = _bare_service(KlineRepository(DataStore(tmp_path)))
    calls: list[str] = []
    svc._flush_live_enriched = lambda df, extra, asset_type="stock", merge=False: calls.append(asset_type)
    svc._enriched_worker = _LatestSnapshotWorker("t", svc._handle_enriched)

    svc._enriched_worker.submit("stock", (_daily_rows(["600000.SH"], [TODAY]), None, False))
    svc.pause("pipeline")
    try:
        assert svc._drain_enriched() == 0
        assert calls == []
    finally:
        svc.resume("pipeline")

    assert svc._drain_enriched() == 1
    assert calls == ["stock"]


def test_enriched_consumer_thread_processes_queue(tmp_path):
    """消费者线程真的会把投递的帧算掉, 并能在 stop 后干净退出。"""
    svc = _bare_service(KlineRepository(DataStore(tmp_path)))
    done = threading.Event()
    svc._flush_live_enriched = lambda df, extra, asset_type="stock", merge=False: done.set()
    svc._enriched_worker = _LatestSnapshotWorker("enriched-test", svc._handle_enriched)

    svc._enriched_worker.start()
    try:
        svc._submit_enriched(_daily_rows(["600000.SH"], [TODAY]), None, asset_type="stock")
        assert done.wait(2.0), "消费者未在 2s 内处理投递帧"
        assert svc._enriched_worker.handled == 1
    finally:
        svc._enriched_worker.stop()
    assert not svc._enriched_worker.running


def test_submit_monitor_without_worker_is_synchronous(tmp_path):
    """未启动消费者时监控评估仍同步执行 (测试/最小实例的既有语义)。"""
    svc = _bare_service(KlineRepository(DataStore(tmp_path)))
    got: list[int] = []
    svc._evaluate_monitors = lambda daily, extra: got.append(1)

    svc._submit_monitor((pl.DataFrame(), None))

    assert got == [1]


def test_monitor_worker_runs_off_caller_thread(tmp_path):
    """监控评估投递后不在调用线程执行 (评估 ~1s, 留着就是直接加在轮询周期上)。"""
    svc = _bare_service(KlineRepository(DataStore(tmp_path)))
    caller = threading.current_thread()
    seen: list[threading.Thread] = []
    done = threading.Event()

    def _evaluate(daily, extra) -> None:
        seen.append(threading.current_thread())
        done.set()

    svc._evaluate_monitors = _evaluate
    worker = _LatestSnapshotWorker("monitor-test", svc._handle_monitor)
    svc._monitor_worker = worker
    worker.start()
    try:
        svc._submit_monitor((pl.DataFrame(), None))
        assert done.wait(2.0), "监控评估未在消费者线程执行"
    finally:
        worker.stop()

    assert seen and seen[0] is not caller
    assert worker.handled == 1


def test_is_polling_active_tracks_phase(tmp_path):
    """重任务用它判断"当日分区是否正在被覆写": 盘中为真, 收盘定版完成后为假。"""
    svc = _bare_service(KlineRepository(DataStore(tmp_path)))
    svc._market_phase = lambda: "afternoon"
    svc._should_poll_for_phase = lambda phase: phase in {"afternoon", "morning_final"}
    assert svc.is_polling_active() is True

    svc._market_phase = lambda: "close_final"
    svc._should_poll_for_phase = lambda phase: False   # 定版已完成, 轮询已停
    assert svc.is_polling_active() is False


def test_poll_loop_keeps_fixed_cadence(tmp_path):
    """周期是「开始到开始」的固定节拍: 工作耗时不得累加到间隔上。"""
    svc = _bare_service(KlineRepository(DataStore(tmp_path)))
    svc._interval = 2.0
    svc._market_phase = lambda: "morning"
    svc._should_fetch_for_phase = lambda phase: True
    on_tick: list[float] = []

    def _fake_fetch(**_kwargs) -> bool:
        on_tick.append(time.monotonic())
        time.sleep(0.6)          # 模拟一轮取数 + 写盘
        return True

    svc._fetch_quotes = _fake_fetch

    def _run() -> None:
        svc._thread = threading.current_thread()
        svc._running = True
        svc._enabled = True
        svc._poll_loop()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    time.sleep(6.5)
    svc._running = False
    thread.join(timeout=3)

    assert len(on_tick) >= 3, f"6.5s 内应至少 3 拍, 实际 {len(on_tick)}"
    gaps = [round(b - a, 2) for a, b in itertools.pairwise(on_tick)]
    # 旧实现是 工作(0.6) + interval(2.0) = 2.6s; 新实现应贴住 2.0s
    assert max(gaps) < 2.3, f"节拍被工作耗时拖长: {gaps}"
    assert svc._tick_overruns == 0, "2.0s 间隔下 0.6s 工作不应超拍"
