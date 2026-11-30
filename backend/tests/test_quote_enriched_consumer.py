"""实时 enriched 的两处改动: 指数全量按当日标的裁剪 / 计算搬进独立消费者。

背景 (2026-11-30 容器日志实测): 指数分支每轮把 599 只指数的 90 天历史全量重算,
最后只保留当日拉到的 8 行 —— compute_enriched 59,802 行 0.90s vs 404 行 0.03s,
330 轮累计 724s, 且它跑在轮询线程里, 把 6s 周期拖到 9~18s。
"""
from __future__ import annotations

import threading
from datetime import date, timedelta

import polars as pl

from app.indicators import pipeline as pipeline_mod
from app.services.quote_service import QuoteService
from app.tickflow.repository import DataStore, KlineRepository

TODAY = date(2026, 11, 30)


def _bare_service(repo: KlineRepository) -> QuoteService:
    """最小实例: 不跑 __init__ (它会读用户 preferences), 只装本文件用到的状态。"""
    svc = QuoteService.__new__(QuoteService)
    svc._repo = repo
    svc._pause_owners = set()
    svc._pause_lock = threading.Lock()
    svc._enriched_pending = {}
    svc._enriched_lock = threading.Lock()
    svc._enriched_wake = threading.Event()
    svc._enriched_stop = threading.Event()
    svc._enriched_thread = None
    svc._enriched_coalesced = 0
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


def test_submit_enriched_coalesces_to_latest_frame(tmp_path):
    """同一资产连投两帧: 只算最新那帧, 中间帧记一次被顶掉。"""
    svc = _bare_service(KlineRepository(DataStore(tmp_path)))
    calls: list[float] = []
    svc._flush_live_enriched = lambda df, extra, asset_type="stock", merge=False: calls.append(
        float(df["close"][0])
    )
    svc._enriched_thread = object()  # 假装消费者已启动 → 走投递路径

    svc._submit_enriched(_daily_rows(["600000.SH"], [TODAY], close=10.0), None, asset_type="stock")
    svc._submit_enriched(_daily_rows(["600000.SH"], [TODAY], close=11.0), None, asset_type="stock")

    assert calls == [], "投递不应同步计算"
    assert svc._drain_enriched() == 1
    assert calls == [11.0], "只应计算最新一帧"
    assert svc._enriched_coalesced == 1


def test_submit_enriched_without_worker_is_synchronous(tmp_path):
    """未启动消费者 (最小实例/start 之前): 保持原有的同步语义。"""
    svc = _bare_service(KlineRepository(DataStore(tmp_path)))
    calls: list[float] = []
    svc._flush_live_enriched = lambda df, extra, asset_type="stock", merge=False: calls.append(
        float(df["close"][0])
    )

    svc._submit_enriched(_daily_rows(["600000.SH"], [TODAY], close=10.0), None, asset_type="stock")

    assert calls == [10.0]


def test_drain_enriched_keeps_pending_while_paused(tmp_path):
    """管道/数据修正期间不算 enriched, 待办留到恢复后 (与取数同一守卫)。"""
    svc = _bare_service(KlineRepository(DataStore(tmp_path)))
    calls: list[str] = []
    svc._flush_live_enriched = lambda df, extra, asset_type="stock", merge=False: calls.append(asset_type)
    svc._enriched_thread = object()

    svc._submit_enriched(_daily_rows(["600000.SH"], [TODAY]), None, asset_type="stock")
    svc.pause("pipeline")
    try:
        assert svc._drain_enriched() == 0
        assert calls == []
        assert "stock" in svc._enriched_pending
    finally:
        svc.resume("pipeline")

    assert svc._drain_enriched() == 1
    assert calls == ["stock"]


def test_enriched_consumer_thread_processes_queue(tmp_path):
    """消费者线程真的会把投递的帧算掉, 并能在 stop 后干净退出。"""
    svc = _bare_service(KlineRepository(DataStore(tmp_path)))
    done = threading.Event()
    svc._flush_live_enriched = lambda df, extra, asset_type="stock", merge=False: done.set()

    svc._enriched_thread = threading.Thread(target=svc._enriched_loop, daemon=True)
    svc._enriched_thread.start()
    try:
        svc._submit_enriched(_daily_rows(["600000.SH"], [TODAY]), None, asset_type="stock")
        assert done.wait(2.0), "消费者未在 2s 内处理投递帧"
    finally:
        svc._enriched_stop.set()
        svc._enriched_wake.set()
        svc._enriched_thread.join(timeout=3)
    assert not svc._enriched_thread.is_alive()
