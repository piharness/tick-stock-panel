"""数据维护状态：把「日历期望 + 本地覆盖 + 四个产物」折叠成两行状态的纯函数测试。

这个模块最容易犯的错不是算错日期，而是**判不了时给假绿**：
2026-11-23 的现场就是体检不可用/口径不对，页面却显示「已是最新」。
所以这里单独钉住 fail-closed 分支。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import maintenance as api
from app.services import maintenance as svc
from app.services import stale
from app.services import pipeline_jobs
from app.services.pipeline_jobs import JobStore


@pytest.fixture(autouse=True)
def _isolate_job_store(tmp_path: Path, monkeypatch):
    """把 job_store 隔离到临时目录，杜绝触碰真实 data/job_store。

    这里的测试多用 ``monkeypatch.setattr(svc.job_store, ...)`` 或
    ``pipeline_jobs.job_store`` 打桩。monkeypatch 保存原属性时要先 ``getattr``，
    而 ``_LazyJobStore`` 会因此惰性实例化到 ``settings.data_dir/job_store``
    （真实数据目录）；实例化的 ``_reap_orphans`` 一旦扫到 running 任务文件就会
    补录写盘，触发沙箱 bulk-guard 的 ``SystemExit(1)`` —— 6 条测试同时爆掉，
    且只在生产数据更新进行中才复现。换成 tmp 下的真实 store，打桩与调用都安全。
    """
    store = JobStore(store_dir=tmp_path / "job_store")
    monkeypatch.setattr(svc, "job_store", store)
    monkeypatch.setattr(pipeline_jobs, "job_store", store)
    yield


def _audit(**facts) -> dict:
    base = {
        "now": "2026-11-23T19:50",
        "expected_session": "2026-11-23",
        "phase": "closed",
        "asof": "2026-11-23",
        "replay_end": "2026-11-23",
        "account_asof": "2026-11-23",
        "cash_leg_asof": "2026-11-23",
    }
    base.update(facts)
    return {"facts": base, "rows": []}


def _client(tmp_path: Path) -> TestClient:
    app = FastAPI()
    app.include_router(api.router)
    app.state.data_dir = tmp_path
    return TestClient(app)


def test_fresh_domains_have_no_stale():
    st = svc.build_status(_audit(), "2026-11-23", None)
    assert st["stale"] is False
    assert [d["stale"] for d in st["domains"]] == [False]
    assert st["expected"] == "2026-11-23"


def test_kline_behind_is_reported_separately():
    st = svc.build_status(_audit(), "2026-11-20", None)
    assert st["domains"][0]["stale"] is True


def test_audit_unavailable_fails_closed():
    """体检不可用时判「需要更新」，不能判「已最新」。"""
    for audit in (None, {}, {"facts": {}}):
        st = svc.build_status(audit, "2026-11-23", None)
        assert st["stale"] is True, audit
        assert all(d["stale"] for d in st["domains"])
        assert "无法判断" in st["domains"][0]["detail"]


def test_kline_asof_takes_pipeline_products_not_just_daily(tmp_path: Path, monkeypatch):
    """行情域 asof = 日K / enriched / ETF / 指数 的最小值。

    2026-11-24 的现场：日K 已到当日、enriched 与 ETF 停在昨天，维护入口却判
    「行情最新」，于是只跑手册、不补数据，手册拿着旧 ETF 必然报错，点多少次都一样。
    """
    import polars as pl

    from app.services import preferences

    def _write(table: str, part: str, days: list[str]) -> None:
        path = tmp_path / table / part
        path.mkdir(parents=True, exist_ok=True)
        pl.DataFrame({"date": days, "symbol": ["a"] * len(days)}).write_parquet(path / "part.parquet")

    _write("kline_daily", "date=2026-11", ["2026-11-23", "2026-11-24"])
    _write("kline_daily_enriched", "date=2026-11-23", ["2026-11-23"])
    _write("kline_etf_daily", "date=2026-11", ["2026-11-24"])
    _write("kline_index_daily", "date=2026-11", ["2026-11-24"])
    monkeypatch.setattr(preferences, "get_pipeline_pull_etf", lambda: True)
    monkeypatch.setattr(preferences, "get_pipeline_pull_index", lambda: True)
    svc.reset_cache()

    # enriched 与 ETF 都落后 → 取最早的那个
    assert svc._kline_last(tmp_path) == "2026-11-23"

    # 关掉 ETF 拉取后不再拿 ETF 当落后依据（否则永远提示更新）
    _write("kline_daily_enriched", "date=2026-11-24", ["2026-11-24"])
    _write("kline_etf_daily", "date=2026-11", ["2026-11-23"])
    monkeypatch.setattr(preferences, "get_pipeline_pull_etf", lambda: False)
    svc.reset_cache()
    assert svc._kline_last(tmp_path) == "2026-11-24"

    # 产物缺失时 fail-closed：判不了按落后处理
    only_stock = tmp_path / "only_stock"
    (only_stock / "kline_daily" / "date=2026-11").mkdir(parents=True)
    pl.DataFrame({"date": ["2026-11-24"], "symbol": ["a"]}).write_parquet(
        only_stock / "kline_daily" / "date=2026-11" / "part.parquet"
    )
    (only_stock / "kline_daily_enriched" / "date=2026-11-24").mkdir(parents=True)
    pl.DataFrame({"date": ["2026-11-24"], "symbol": ["a"]}).write_parquet(
        only_stock / "kline_daily_enriched" / "date=2026-11-24" / "part.parquet"
    )
    monkeypatch.setattr(preferences, "get_pipeline_pull_etf", lambda: True)
    monkeypatch.setattr(preferences, "get_pipeline_pull_index", lambda: True)
    svc.reset_cache()
    assert svc._kline_last(only_stock) is None


def test_active_job_is_surfaced_for_takeover(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(svc, "audit_snapshot", lambda **_k: _audit())
    monkeypatch.setattr(svc, "_kline_last", lambda _d: "2026-11-20")
    monkeypatch.setattr(svc, "_active_job", lambda: {"id": "abc123", "status": "running", "stage": "pipeline", "pct": 70, "message": "日K同步"})

    body = _client(tmp_path).get("/api/maintenance").json()
    assert body["job"]["id"] == "abc123"
    assert body["stale"] is True
    assert body["domains"][0]["asof"] == "2026-11-20"


def test_audit_exit_one_still_parses_json(tmp_path: Path):
    """退出码 1 = 有产物落后，不是脚本坏了；JSON 必须照常解析。

    这一条是 2026-11-23 的回归：把 1 当失败，状态就成了 unknown，
    页面只会说「无法判断」，看不出到底哪条链落后。
    """
    script = tmp_path / "fake_audit.py"
    script.write_text(
        "import json,sys\nprint(json.dumps({'facts':{'expected_session':'2026-11-23'}}))\nsys.exit(1)\n",
        encoding="utf-8",
    )
    got = svc._run_json(script, timeout=10)
    assert got and got["facts"]["expected_session"] == "2026-11-23"


def test_audit_exit_two_with_bad_payload_degrades(tmp_path: Path):
    script = tmp_path / "broken.py"
    script.write_text("print('not json')\nraise SystemExit(1)\n", encoding="utf-8")
    assert svc._run_json(script, timeout=10) is None


def test_pending_job_is_not_lost_by_list_truncation(monkeypatch):
    """pending 任务没有 started_at，list_recent 会把它排到末尾截掉。

    2026-11-23 的现场：任务在排队，维护卡却显示「更新数据」可点。
    """
    monkeypatch.setattr(svc.job_store, "active_id", lambda domain=None: "pending1")
    monkeypatch.setattr(svc.job_store, "get", lambda _id: {
        "id": "pending1", "status": "pending", "stage": "init", "progress": 0,
        "started_at": None, "log": [{"msg": "等待其他计算任务完成…"}],
    })
    job = svc._active_job()
    assert job and job["id"] == "pending1"
    assert job["message"].startswith("等待")


def test_run_skips_without_creating_a_job(tmp_path: Path, monkeypatch):
    """全最新时不建空任务：空任务会占住单飞槽，让真正的更新排不上。"""
    monkeypatch.setattr(svc, "audit_snapshot", lambda **_k: _audit())
    monkeypatch.setattr(svc, "_kline_last", lambda _d: "2026-11-23")

    body = _client(tmp_path).post("/api/maintenance/run").json()
    assert body["skipped"] is True
    assert "job_id" not in body


# ---------------------------------------------------------------- 自愈：计划 + 复核


def _domain_status(
    *, kline_stale: bool, phase: str = "closed",
    expected: str = "2026-11-24",
) -> dict:
    return {
        "phase": phase,
        "expected": expected,
        "stale": kline_stale,
        "domains": [
            {"id": "kline", "label": "行情数据", "asof": "2026-11-23", "stale": kline_stale,
             "detail": "落后：增强 2026-11-23、ETF 2026-11-23", "parts": []},
        ],
    }


def _run_all(monkeypatch, snapshots: list[dict]) -> list[str]:
    """按顺序喂状态快照，记录实际执行了哪几条链。"""
    from app.jobs import daily_pipeline as dp

    seq = iter(snapshots)
    monkeypatch.setattr(svc, "_snapshot", lambda _d: next(seq))
    monkeypatch.setattr(svc, "reset_cache", lambda: None)
    calls: list[str] = []
    # 维护链走管道**信封**（暂停行情 + 刷缓存），不直调 run_now —— 信封本身由
    # tests/test_pipeline_envelope.py 负责，这里只关心「哪几条链被执行」。
    monkeypatch.setattr(
        dp, "run_pipeline_guarded", lambda *a, **k: calls.append("pipeline") or {},
    )
    return calls


def test_plan_puts_pipeline_first():
    plan = svc.build_plan(_domain_status(kline_stale=True))
    assert [p["action"] for p in plan] == ["pipeline"]
    assert "增强" in plan[0]["reason"]  # 说清缺哪张表，不是笼统「行情落后」


def test_run_all_runs_pipeline_and_verifies(monkeypatch):
    calls = _run_all(monkeypatch, [
        _domain_status(kline_stale=True),
        _domain_status(kline_stale=False),
    ])

    out = svc.run_all(None, None, Path("."), lambda *a, **k: None)

    assert calls == ["pipeline"]
    assert out["executed"] == ["pipeline"]
    assert out["converged"] is True


def test_run_all_stops_when_market_not_converged(monkeypatch):
    """管道「没抛异常」不等于每张产物都到了 expected（供应迟交时 ETF 写 0 行）。"""
    calls = _run_all(monkeypatch, [
        _domain_status(kline_stale=True),
        _domain_status(kline_stale=True),  # 管道跑完 ETF 仍缺
    ])

    with pytest.raises(svc.MaintenanceNotConverged) as exc:
        svc.run_all(None, None, Path("."), lambda *a, **k: None)

    assert calls == ["pipeline"]
    assert "行情链未补齐" in str(exc.value)
    assert "ETF 2026-11-23" in str(exc.value)


def test_run_all_waits_for_late_publishing_tables_instead_of_failing(monkeypatch):
    """只差 ETF/指数且源还没发 → 不跑管道、不报失败，返回 waiting。"""
    from app.services import market_publish

    stale = {
        "phase": "closed",
        "expected": "2026-12-15",
        "stale": True,
        "domains": [{
            "id": "kline", "label": "行情数据", "stale": True,
            "detail": "落后：ETF 2026-12-14、指数 2026-12-14",
            "parts": [
                {"id": "daily", "asof": "2026-12-15", "stale": False},
                {"id": "enriched", "asof": "2026-12-15", "stale": False},
                {"id": "etf", "asof": "2026-12-14", "stale": True},
                {"id": "index", "asof": "2026-12-14", "stale": True},
            ],
        }],
    }
    calls = _run_all(monkeypatch, [stale])
    monkeypatch.setattr(market_publish, "latest_published", lambda *a, **k: "2026-12-14")

    out = svc.run_all(None, None, Path("."), lambda *a, **k: None)

    assert calls == [], "源未发布时不该重跑整条管道"
    assert out["waiting"] is True and out["converged"] is False
    assert "等待数据源发布 2026-12-15" in out["waiting_reason"]


def test_run_all_marks_waiting_after_pipeline_if_source_still_not_published(monkeypatch):
    """管道跑完源仍未发：结果标 waiting，不抛 MaintenanceNotConverged。"""
    from app.jobs import daily_pipeline
    from app.services import market_publish

    stale = {
        "phase": "closed", "expected": "2026-12-15", "stale": True,
        "domains": [{
            "id": "kline", "label": "行情数据", "stale": True,
            "detail": "落后：ETF 2026-12-14、指数 2026-12-14",
            "parts": [
                {"id": "daily", "asof": "2026-12-15", "stale": False},
                {"id": "enriched", "asof": "2026-12-15", "stale": False},
                {"id": "etf", "asof": "2026-12-14", "stale": True},
                {"id": "index", "asof": "2026-12-14", "stale": True},
            ],
        }],
    }
    # 第一次快照给 daily 落后（触发管道）；第二次仍只差 ETF/指数且源未发。
    first = {
        **stale,
        "domains": [{**stale["domains"][0], "parts": [
            {"id": "daily", "asof": "2026-12-14", "stale": True},
            {"id": "enriched", "asof": "2026-12-14", "stale": True},
            {"id": "etf", "asof": "2026-12-14", "stale": True},
            {"id": "index", "asof": "2026-12-14", "stale": True},
        ]}],
    }
    seq = iter([first, stale])
    monkeypatch.setattr(svc, "_snapshot", lambda _d: next(seq))
    monkeypatch.setattr(market_publish, "latest_published", lambda *a, **k: "2026-12-14")
    calls: list[str] = []
    monkeypatch.setattr(
        daily_pipeline, "run_pipeline_guarded",
        lambda *a, **k: calls.append("pipeline") or {},
    )

    out = svc.run_all(None, None, Path("."), lambda *a, **k: None)

    assert calls == ["pipeline"]
    assert out["waiting"] is True and out["converged"] is False
    assert "等待数据源发布 2026-12-15" in out["waiting_reason"]


def test_run_all_skips_when_nothing_stale(monkeypatch):
    calls = _run_all(monkeypatch, [_domain_status(kline_stale=False)])

    out = svc.run_all(None, None, Path("."), lambda *a, **k: None)

    assert calls == []
    assert out["skipped"] is True and out["converged"] is True


# ─────────────────────────── 探针：单飞 + 陈旧可用 ───────────────────────────
# 2026-11-30 现场：状态每 2s 轮询，audit 子进程在管道占满 CPU 时要几十秒。
# 「过期就重算」把一次慢探针放大成几十个并发子进程，全站一起卡。
# 这几条钉住三件事：读路径不执行 loader、冷启动只算一次、force 真的重算。


def _wait_until(pred, timeout: float = 3.0) -> bool:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return False


def test_probe_slot_cold_reads_run_loader_once():
    import threading
    import time

    slot = svc._TTLSlot("t")
    calls: list[int] = []

    def loader():
        calls.append(1)
        time.sleep(0.15)
        return {"v": 1}

    out: list[dict] = []
    threads = [threading.Thread(target=lambda: out.append(slot.get(loader, ttl=20))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert calls == [1], "冷启动并发只允许一个 leader 执行 loader"
    assert out == [{"v": 1}] * 8


def test_probe_slot_serves_stale_immediately_and_refreshes_in_background():
    import threading
    import time

    slot = svc._TTLSlot("t")
    slot.get(lambda: {"v": 1}, ttl=0.01)
    time.sleep(0.02)

    gate = threading.Event()
    calls: list[str] = []

    def slow():
        calls.append("slow")
        assert gate.wait(2.0)
        return {"v": 2}

    started = time.perf_counter()
    value = slot.get(slow, ttl=0.01)
    elapsed = time.perf_counter() - started

    assert value == {"v": 1}, "过期后先给旧值，不能阻塞在刷新上"
    assert elapsed < 0.1
    # 刷新进行中再读一次：不得再起第二个线程
    assert slot.get(slow, ttl=0.01) == {"v": 1}
    assert _wait_until(lambda: calls == ["slow"])
    gate.set()
    assert _wait_until(lambda: slot.get(slow, ttl=999) == {"v": 2})


def test_probe_slot_keeps_last_value_when_refresh_fails():
    import time

    slot = svc._TTLSlot("t")
    slot.get(lambda: {"v": 1}, ttl=0.01)
    time.sleep(0.02)

    assert slot.get(lambda: None, ttl=0.01) == {"v": 1}
    assert _wait_until(lambda: slot._retry_at > 0), "后台失败要留下退避标记"

    calls: list[int] = []
    assert slot.get(lambda: calls.append(1) or {"v": 9}, ttl=0.01) == {"v": 1}
    assert calls == [], "退避期内不得反复起子进程"


def test_probe_slot_force_recomputes_even_when_fresh():
    slot = svc._TTLSlot("t")
    assert slot.get(lambda: {"v": 1}, ttl=999) == {"v": 1}
    assert slot.get(lambda: {"v": 2}, ttl=999, force=True) == {"v": 2}


def test_audit_snapshot_reuses_then_forces(monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(svc, "_run_json", lambda *a, **k: calls.append(1) or {"facts": {}})
    svc.reset_cache()

    svc.audit_snapshot()
    svc.audit_snapshot()
    assert len(calls) == 1, "TTL 内两次读只应算一次"

    svc.audit_snapshot(ttl=0)
    assert len(calls) == 2, "ttl=0 是维护判定用的强制重算，不能搭缓存顺风车"


def test_status_exposes_snapshot_age(monkeypatch):
    svc.reset_cache()
    monkeypatch.setattr(svc, "audit_snapshot", lambda **_k: _audit())
    monkeypatch.setattr(svc, "_kline_last", lambda _d: "2026-11-23")
    monkeypatch.setattr(svc, "_active_job", lambda: None)
    monkeypatch.setattr(svc, "_last_job", lambda: None)
    monkeypatch.setattr(svc, "market_parts", lambda _d: {"daily": "2026-11-23"})

    st = svc.status(Path("."))

    # 体检被替换成常量时没有真实结算时间 —— 必须给 None（页面显示未知），不能编一个 0。
    assert "snapshot_age_s" in st and st["snapshot_age_s"] is None


def test_probe_slot_follower_degrades_instead_of_waiting_forever(monkeypatch):
    """跟随者不许把请求押在别人的长探测上。

    2026-11-30 10:00–11:00 的现场: 探针从 68ms 变成几十秒, FastAPI 线程池里的
    等待者不释放, 后面的轮询排队到 47 分钟。有界等待后, 超时方回旧值降级。
    """
    import threading
    import time

    monkeypatch.setattr(stale, "PROBE_WAIT_S", 0.05)
    slot = svc._TTLSlot("t")
    gate = threading.Event()

    def slow():
        gate.wait(3.0)
        return {"v": 1}

    leader = threading.Thread(target=lambda: slot.get(slow, ttl=20))
    leader.start()
    assert _wait_until(lambda: slot._flight is not None), "leader 应已就位"

    started = time.perf_counter()
    assert slot.get(slow, ttl=20) is None
    assert time.perf_counter() - started < 1.0, "跟随者必须在上限内返回"

    gate.set()
    leader.join(5)
    assert slot.get(slow, ttl=999) == {"v": 1}, "leader 算完后照常入缓存"


def test_probe_slot_force_reports_busy_instead_of_blocking(monkeypatch):
    """force(维护判定用) 拿不到计算权时必须显式报忙, 不能挂住作业线程。"""
    import threading

    monkeypatch.setattr(stale, "PROBE_WAIT_S", 0.05)
    slot = svc._TTLSlot("t")
    gate = threading.Event()

    leader = threading.Thread(
        target=lambda: slot.get(lambda: gate.wait(3.0) or {"v": 1}, ttl=999)
    )
    leader.start()
    assert _wait_until(lambda: slot._compute.locked()), "leader 应已持锁"

    with pytest.raises(stale.ProbeBusyError):
        slot.get(lambda: {"v": 2}, ttl=999, force=True)

    gate.set()
    leader.join(5)


def test_market_parts_never_scans_the_whole_calendar(tmp_path, monkeypatch):
    """`_compute_market_parts` 只许取「最新一天」，不许调 `kline_trading_days`。

    2026-12-01 09:38 实测：`kline_trading_days` 19.96s/次（盘中写入改最新月分区
    mtime ⇒ 指纹失配 ⇒ 全扫 590 个分区），而 status 的 TTL 也是 20s —— 计算时间
    等于缓存时间，等于没有缓存，于是每 2s 一次的轮询把等待者堆成一列
    （18 个在飞全是 /api/maintenance，线程池 100 个位置空着 97 个）。
    这里直接把「回去扫日历」钉成失败。
    """
    from app.services import preferences, trading_days

    def _boom(_data_dir):
        raise AssertionError("_compute_market_parts 不许全扫交易日历")

    monkeypatch.setattr(trading_days, "kline_trading_days", _boom)
    monkeypatch.setattr(preferences, "get_pipeline_pull_etf", lambda: True)
    monkeypatch.setattr(preferences, "get_pipeline_pull_index", lambda: True)
    monkeypatch.setattr(
        svc, "_partition_table_asof", lambda _d, table: f"{table}-asof",
    )

    parts = svc._compute_market_parts(tmp_path)
    assert parts == {
        "daily": "kline_daily-asof",
        "enriched": "kline_daily_enriched-asof",
        "etf": "kline_etf_daily-asof",
        "index": "kline_index_daily-asof",
    }


# ─────────────────────── 分区 asof：目录在 ≠ 数据在 ───────────────────────
# 2026-12-03 假绿：日分区目录建出来但里面没数据，旧的 is_dir() 判成「已到当日」。


def test_partition_table_asof_ignores_empty_day_partition(tmp_path, monkeypatch):
    import datetime as _dt

    import polars as pl

    import app.market_time as mt

    base = tmp_path / "kline_daily_enriched"
    empty = base / "date=2026-12-03"
    empty.mkdir(parents=True)
    pl.DataFrame({"date": ["2026-12-03"], "symbol": ["a"]}).head(0).write_parquet(
        empty / "part.parquet"
    )
    prev = base / "date=2026-12-02"
    prev.mkdir(parents=True)
    pl.DataFrame({"date": ["2026-12-02"], "symbol": ["a"]}).write_parquet(prev / "part.parquet")
    monkeypatch.setattr(mt, "cn_today", lambda: _dt.date(2026, 12, 3))

    assert svc._partition_table_asof(tmp_path, "kline_daily_enriched") == "2026-12-02"


def test_partition_table_asof_returns_day_that_has_data(tmp_path, monkeypatch):
    import datetime as _dt

    import polars as pl

    import app.market_time as mt

    base = tmp_path / "kline_daily_enriched"
    d = base / "date=2026-12-03"
    d.mkdir(parents=True)
    pl.DataFrame({"date": ["2026-12-03"], "symbol": ["a"]}).write_parquet(d / "part.parquet")
    monkeypatch.setattr(mt, "cn_today", lambda: _dt.date(2026, 12, 3))

    assert svc._partition_table_asof(tmp_path, "kline_daily_enriched") == "2026-12-03"


def test_scan_latest_asof_skips_empty_newest_day_partition(tmp_path):
    import polars as pl

    base = tmp_path / "kline_daily_enriched"
    (base / "date=2026-12-03").mkdir(parents=True)
    pl.DataFrame({"date": ["2026-12-03"], "symbol": ["a"]}).head(0).write_parquet(
        base / "date=2026-12-03" / "part.parquet"
    )
    (base / "date=2026-12-02").mkdir(parents=True)
    pl.DataFrame({"date": ["2026-12-02"], "symbol": ["a"]}).write_parquet(
        base / "date=2026-12-02" / "part.parquet"
    )

    assert svc._scan_latest_asof(base) == "2026-12-02"


def _kline_daily_df(symbol: str, day: str):
    import datetime as _dt

    import polars as pl

    return pl.DataFrame({
        "symbol": [symbol],
        "date": [_dt.date.fromisoformat(day)],
        "open": [10.0], "high": [11.0], "low": [9.0], "close": [10.5],
        "volume": [1000.0], "amount": [10000.0],
    })


def test_scan_latest_asof_reads_manifest_not_parquet(tmp_path, monkeypatch):
    """月分区有 manifest 时 asof 走 manifest，绝不读 parquet（读即触发炸弹）。"""
    import polars as pl

    from app.tickflow.repository import DataStore, KlineRepository

    repo = KlineRepository(DataStore(tmp_path))
    repo.append_daily(_kline_daily_df("600519.SH", "2026-12-03"))

    def _boom(*_a, **_k):
        raise AssertionError("不应读 parquet，应读 manifest")

    monkeypatch.setattr(pl, "read_parquet", _boom)

    assert svc._scan_latest_asof(tmp_path / "kline_daily") == "2026-12-03"


def test_scan_latest_asof_falls_back_without_manifest(tmp_path):
    """历史月分区（无 manifest）仍回退读 date 列，不误判缺件。"""
    import polars as pl

    part = tmp_path / "kline_daily" / "date=2026-11"
    part.mkdir(parents=True)
    pl.DataFrame({"date": ["2026-11-27"], "symbol": ["a"]}).write_parquet(part / "part.parquet")

    assert svc._scan_latest_asof(tmp_path / "kline_daily") == "2026-11-27"


def test_run_all_materializes_derived_conclusions(tmp_path, monkeypatch):
    """物化只有**一个**收口：run_all 外层包一层，任何正常返回都要走到。

    逐条返回路径加调用迟早漏一条，而漏掉的那条恰是「什么也没干」的路径 ——
    也就是重启后最常走的那条（数据已最新，但仍然需要把派生结论物化出来）。
    """
    from types import SimpleNamespace

    from app.services import sector_rotation

    _run_all(monkeypatch, [_domain_status(kline_stale=False)])
    seen: list[str] = []
    monkeypatch.setattr(
        sector_rotation, "materialize",
        lambda _repo: seen.append("called") or {"written": [], "skipped": []},
    )
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))

    out = svc.run_all(repo, None, Path("."), lambda *a, **k: None)

    assert out["skipped"] is True
    assert seen == ["called"], "「全最新」这条路径也必须物化"


def test_run_all_survives_materialize_failure(tmp_path, monkeypatch):
    """物化是加速手段，不是正确性前提：它炸了不能把一次成功的维护变成失败。"""
    from types import SimpleNamespace

    from app.services import sector_rotation

    _run_all(monkeypatch, [_domain_status(kline_stale=False)])

    def boom(_repo):
        raise RuntimeError("物化炸了")

    monkeypatch.setattr(sector_rotation, "materialize", boom)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))

    out = svc.run_all(repo, None, Path("."), lambda *a, **k: None)

    assert out["skipped"] is True
    assert "converged" in out


def test_run_all_materializes_derived_conclusions(tmp_path, monkeypatch):
    """物化只有**一个**收口：run_all 外层包一层，任何正常返回都要走到。

    逐条返回路径加调用迟早漏一条，而漏掉的那条恰是「什么也没干」的路径 ——
    也就是重启后最常走的那条（数据已最新，但仍然需要把派生结论物化出来）。
    """
    from types import SimpleNamespace

    from app.services import sector_rotation

    _run_all(monkeypatch, [_domain_status(kline_stale=False)])
    seen: list[str] = []
    monkeypatch.setattr(
        sector_rotation, "materialize",
        lambda _repo: seen.append("called") or {"written": [], "skipped": []},
    )
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))

    out = svc.run_all(repo, None, Path("."), lambda *a, **k: None)

    assert out["skipped"] is True
    assert seen == ["called"], "「全最新」这条路径也必须物化"


def test_run_all_survives_materialize_failure(tmp_path, monkeypatch):
    """物化是加速手段，不是正确性前提：它炸了不能把一次成功的维护变成失败。"""
    from types import SimpleNamespace

    from app.services import sector_rotation

    _run_all(monkeypatch, [_domain_status(kline_stale=False)])

    def boom(_repo):
        raise RuntimeError("物化炸了")

    monkeypatch.setattr(sector_rotation, "materialize", boom)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))

    out = svc.run_all(repo, None, Path("."), lambda *a, **k: None)

    assert out["skipped"] is True
    assert "converged" in out


def test_run_all_flattens_pipeline_result(monkeypatch):
    """管道结果必须拍平到顶层：任务面板/今日读模型按同一套字段读 summary。"""
    from app.jobs import daily_pipeline as dp

    seq = iter([_domain_status(kline_stale=True), _domain_status(kline_stale=False)])
    monkeypatch.setattr(svc, "_snapshot", lambda _d: next(seq))
    monkeypatch.setattr(svc, "reset_cache", lambda: None)
    monkeypatch.setattr(
        dp, "run_pipeline_guarded",
        lambda *a, **k: {"daily_days": 1, "enriched_days": 10, "skipped_stages": [],
                         "skipped_cards": []},
    )

    out = svc.run_all(None, None, Path("."), lambda *a, **k: None)

    assert out["daily_days"] == 1
    assert out["enriched_days"] == 10
    assert out["executed"] == ["pipeline"]
    assert out["converged"] is True
    assert "pipeline" not in out
