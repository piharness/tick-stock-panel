"""行情管道自愈补跑（`market_data` 收敛项）: 15:35 那次被打断时，按数据状态补。

判据必须是**数据状态**而不是 JobStore 记录 —— 记录只说明「跑过」，不说明「齐了」。
2026-11-30 当天 15:35 / 16:47 两次管道都被超时杀死，两次都留有 failed 记录但当天
useful 数据一天没进；若只按记录判，会认为「今天跑过了」而跳过。

2026-12-03: 20:40 的固定补跑时刻已删，改由 reconciler 的 `market_data` 收敛项每
60s 巡检 —— `verify()` 读维护页行情域（`maintenance.market_status`），返回
「数据齐了没有」（False = 缺，要补跑）。
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import polars as pl

from app.jobs import daily_pipeline
from app.market_time import cn_today
from app.services import maintenance, preferences, reconcile, regime_builder


def _repo(tmp_path):
    return SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))


def _verify(tmp_path) -> bool:
    """market_data 收敛项的 verify —— 数据齐了返回 True，缺返回 False。"""
    return daily_pipeline._market_data_reconciler_item(_repo(tmp_path), capset=None).verify()


def _write(table: str, part: str, days: list[str], tmp_path: Path) -> None:
    path = tmp_path / table / part
    path.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"date": days, "symbol": ["a"] * len(days)}).write_parquet(
        path / "part.parquet"
    )


def _status(*, stale: bool, detail: str = "落后：ETF") -> dict:
    return {
        "phase": "post",
        "stale": stale,
        "domains": [
            {"id": "kline", "label": "行情数据", "stale": stale, "detail": detail},
        ],
    }


# ── 判据只有一个来源 ────────────────────────────────────────────────

def test_market_data_verify_defers_to_the_maintenance_kline_domain(monkeypatch):
    """判据就是维护页那一个布尔 —— 不在这里复制第二份。

    `_verify` 在布尔之后还有一道「跨日缺口」对账（asof 到了但中间缺一天）。这里把
    它钉成「无洞」：本用例只问布尔，洞的判定不是它的被测对象，否则临时目录里
    只有今天一个分区、必然被算成有洞，负控永远过不了。
    """
    monkeypatch.setattr(reconcile, "market_daily_holes", lambda _d, _e: {})
    monkeypatch.setattr(maintenance, "status", lambda _d: _status(stale=True))
    monkeypatch.setattr(daily_pipeline._prefs, "get_pipeline_regime_enabled", lambda: False)
    assert _verify(Path("/nonexistent")) is False  # 落后 → 未齐，要补

    monkeypatch.setattr(maintenance, "status", lambda _d: _status(stale=False))
    assert _verify(Path("/nonexistent")) is True  # 已齐 → 不补


def test_market_data_sees_half_a_pipeline_not_just_the_enriched_file(tmp_path, monkeypatch):
    """当日 enriched 在、ETF 停在昨天 → 判未齐（旧判据在这里说「已齐」）。

    这是 2026-11-24 的现场: 日K 与 enriched 都到了当日, ETF 还停在上一交易日,
    维护入口因此跳过行情、只跑手册, 手册拿旧 ETF 必然体检失败, 点多少次都一样。
    """
    today = cn_today()
    yesterday = today - timedelta(days=1)
    month = today.strftime("date=%Y-%m")
    _write("kline_daily", month, [yesterday.isoformat(), today.isoformat()], tmp_path)
    _write("kline_daily_enriched", f"date={today}", [today.isoformat()], tmp_path)
    _write("kline_index_daily", month, [today.isoformat()], tmp_path)
    _write("kline_etf_daily", month, [yesterday.isoformat()], tmp_path)

    monkeypatch.setattr(preferences, "get_pipeline_pull_etf", lambda: True)
    monkeypatch.setattr(preferences, "get_pipeline_pull_index", lambda: True)
    monkeypatch.setattr(maintenance, "audit_snapshot",
                        lambda **_k: {"facts": {"expected_session": today.isoformat(),
                                                "phase": "post"}})
    monkeypatch.setattr(maintenance, "_active_job", lambda: None)
    monkeypatch.setattr(maintenance, "_last_job", lambda: None)
    maintenance.reset_cache()
    monkeypatch.setattr(daily_pipeline._prefs, "get_pipeline_regime_enabled", lambda: False)

    # 旧判据的证人: 它只看得见这个文件, 而 ETF 落后它一个字也说不出
    assert (tmp_path / "kline_daily_enriched" / f"date={today}" / "part.parquet").exists()

    assert _verify(tmp_path) is False


def test_market_data_quiet_when_every_table_reached_today(tmp_path, monkeypatch):
    """四张产物都到当日 → 判已齐，不补。负控: 没有它, 上面那条可以用「恒 False」通过。"""
    today = cn_today().isoformat()
    month = today[:7]
    for table in ("kline_daily", "kline_etf_daily", "kline_index_daily"):
        _write(table, f"date={month}", [today], tmp_path)
    _write("kline_daily_enriched", f"date={today}", [today], tmp_path)

    monkeypatch.setattr(preferences, "get_pipeline_pull_etf", lambda: True)
    monkeypatch.setattr(preferences, "get_pipeline_pull_index", lambda: True)
    monkeypatch.setattr(maintenance, "audit_snapshot",
                        lambda **_k: {"facts": {"expected_session": today, "phase": "post"}})
    monkeypatch.setattr(maintenance, "_active_job", lambda: None)
    monkeypatch.setattr(maintenance, "_last_job", lambda: None)
    maintenance.reset_cache()
    monkeypatch.setattr(daily_pipeline._prefs, "get_pipeline_regime_enabled", lambda: False)
    monkeypatch.setattr(reconcile, "market_daily_holes", lambda _d, _e: {})

    assert _verify(tmp_path) is True


def test_market_data_neither_reruns_nor_lies_when_the_audit_is_unavailable(
    tmp_path, monkeypatch
):
    """体检不可用（phase=unknown）→ 不跑付费管道，但**也不许**判成「行情已齐」。

    旧契约是 `stale is None → verify True`（测试名 fails-safe），它把两件事合并在
    一起：既挡住了「再跑一遍 33–73 分钟」的决定，也把「不知道」写成了「已齐」——
    于是页面每天显示绿，而它恰恰是最该补跑的时候。两件事必须拆开：

      - `verify` 回答「产物成立吗」：不知道就是不成立（False）；
      - `due` 回答「该不该跑」：判不了就不跑（False + 原因）。

    不跑管道的代价一分没变，多的只是页面不再替一个判不了的结论背书。
    这与 `five_min_fill.is_filled`、`shortline_audit._verify` 是同一条纪律。
    """
    from datetime import datetime

    monkeypatch.setattr(maintenance, "audit_snapshot", lambda **_k: None)
    monkeypatch.setattr(maintenance, "_active_job", lambda: None)
    monkeypatch.setattr(maintenance, "_last_job", lambda: None)
    maintenance.reset_cache()
    monkeypatch.setattr(daily_pipeline._prefs, "get_pipeline_regime_enabled", lambda: False)
    monkeypatch.setattr(reconcile, "market_daily_holes", lambda _d, _e: {})
    monkeypatch.setattr(daily_pipeline, "cn_now", lambda: datetime(2026, 12, 11, 16, 0))
    monkeypatch.setattr(daily_pipeline, "_skip_non_trading_day", lambda _label: False)
    monkeypatch.setattr(
        daily_pipeline._prefs, "get_pipeline_schedule", lambda: {"hour": 15, "minute": 35}
    )

    item = daily_pipeline._market_data_reconciler_item(_repo(tmp_path), capset=None)
    due, reason = item.due()

    assert item.verify() is False, "判不了却写了「已齐」—— 页面会替它背书"
    assert due is False, "判不了时不该拿 33–73 分钟的付费管道赌一个结论"
    assert "判不了" in reason


def test_market_data_produce_uses_targeted_tail_when_only_late_tables_lag(tmp_path, monkeypatch):
    """只差 ETF/指数 → 走定向补齐，不重跑整条管道。"""
    monkeypatch.setattr(
        maintenance, "fresh_market_parts",
        lambda _d: {"daily": "2026-12-15", "enriched": "2026-12-15",
                    "etf": "2026-12-14", "index": "2026-12-14"},
    )
    monkeypatch.setattr(
        daily_pipeline, "_expected_session_and_phase",
        lambda _d: ("2026-12-15", "closed"),
    )
    seen: dict = {}

    def _fake_tracked(fn, label, *, kind="pipeline", source=None):
        seen["label"] = label
        seen["kind"] = kind
        seen["source"] = source
        if label == "market_tail":
            fn(on_progress=None)
        return True

    def _fake_tail(repo, capset, parts, on_progress=None):
        seen["parts"] = list(parts)
        return {"ok": True}

    monkeypatch.setattr(daily_pipeline, "_run_tracked", _fake_tracked)
    monkeypatch.setattr(daily_pipeline, "run_market_tail_guarded", _fake_tail)
    monkeypatch.setattr(
        daily_pipeline, "run_pipeline_guarded",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不该重跑整条管道")),
    )

    item = daily_pipeline._market_data_reconciler_item(_repo(tmp_path), capset=None)
    assert item.produce() is True
    assert seen == {"label": "market_tail", "kind": "pipeline",
                    "source": "reconciler_market", "parts": ["etf", "index"]}


def test_market_data_produce_uses_full_pipeline_when_stock_daily_is_behind(tmp_path, monkeypatch):
    """日K/enriched 也落后 → 仍然走完整管道。"""
    monkeypatch.setattr(
        maintenance, "fresh_market_parts",
        lambda _d: {"daily": "2026-12-14", "enriched": "2026-12-14",
                    "etf": "2026-12-14", "index": "2026-12-14"},
    )
    monkeypatch.setattr(
        daily_pipeline, "_expected_session_and_phase",
        lambda _d: ("2026-12-15", "closed"),
    )
    seen: dict = {}

    def _fake_tracked(fn, label, *, kind="pipeline", source=None):
        seen["label"] = label
        return True

    monkeypatch.setattr(daily_pipeline, "_run_tracked", _fake_tracked)
    monkeypatch.setattr(
        daily_pipeline, "run_market_tail_guarded",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不该走定向补齐")),
    )

    item = daily_pipeline._market_data_reconciler_item(_repo(tmp_path), capset=None)
    assert item.produce() is True
    assert seen["label"] == "market_data"


def test_market_data_needs_catchup_when_regime_behind(tmp_path, monkeypatch):
    """行情齐了但 regime 还停在上一交易日 → 判未齐（regime 是软失败，不会自愈）。"""
    today = cn_today()
    monkeypatch.setattr(daily_pipeline, "cn_today", lambda: today)
    monkeypatch.setattr(maintenance, "status", lambda _d: _status(stale=False))
    monkeypatch.setattr(daily_pipeline._prefs, "get_pipeline_regime_enabled", lambda: True)
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [today - timedelta(days=3)], "state": ["range"], "score": [50.0],
    }))

    assert _verify(tmp_path) is False


# ── 只差 ETF 时先问源，别拿整条管道换一个注定失败的结论 ────────────────
#
# 现场（2026-12-11）：管道 15:35 起跑、15:55 走 ETF 阶段，而 ETF 当日日K 只走
# 官方源、实测 16:2x 才发布 ⇒ 那一轮必然拉不到 ⇒ verify 失败 ⇒ reconciler 退避
# 重跑整条管道（约 18 分钟/次；12-10 跑了两次）。这不是「源没有能力」，是
# 「问得太早」，所以判据要能表达「等源」而不是「再跑一遍」。

def _status_with_parts(expected: str, *, stale_ids: set[str]) -> dict:
    """造一个「只有 stale_ids 这些产物落后」的维护状态（parts 与 expected 齐全）。"""
    behind = "2026-12-10"
    ids = ("daily", "enriched", "etf", "index")
    return {
        "phase": "post",
        "expected": expected,
        "domains": [{
            "id": "kline", "label": "行情数据", "stale": bool(stale_ids),
            "detail": "落后", "asof": behind,
            "parts": [
                {"id": pid, "label": pid, "stale": pid in stale_ids,
                 "asof": behind if pid in stale_ids else expected}
                for pid in ids
            ],
        }],
    }


def _due_env(monkeypatch, *, expected: str, stale_ids: set[str], probe_latest: str | None = None,
             probe_map: dict[str, str | None] | None = None):
    """把 `_due` 的外部依赖钉死，返回探测调用计数器（按资产类型记录）。"""
    from datetime import datetime as _datetime

    from app.services import market_publish

    calls: list[str] = []

    def _probe(asset_type, capset=None, *, refresh=False):
        calls.append(asset_type)
        if probe_map is not None:
            return probe_map.get(asset_type)
        return probe_latest

    monkeypatch.setattr(daily_pipeline, "cn_now", lambda: _datetime(2026, 12, 11, 16, 0))
    monkeypatch.setattr(daily_pipeline, "_skip_non_trading_day", lambda _l: False)
    monkeypatch.setattr(daily_pipeline._prefs, "get_pipeline_schedule",
                        lambda: {"hour": 15, "minute": 35})
    monkeypatch.setattr(maintenance, "status",
                        lambda _d: _status_with_parts(expected, stale_ids=stale_ids))
    monkeypatch.setattr(market_publish, "latest_published", _probe)
    return calls


def test_market_data_waits_for_the_etf_source_instead_of_rerunning(tmp_path, monkeypatch):
    """只差 ETF、源还没发当日 → 不跑管道，等（这就是 16:00–16:50 那段常态）。"""
    calls = _due_env(monkeypatch, expected="2026-12-11", stale_ids={"etf"},
                     probe_latest="2026-12-10")
    item = daily_pipeline._market_data_reconciler_item(_repo(tmp_path), capset=None)

    due, reason = item.due()

    assert due is False, "源还没发当日数据，重跑整条管道只会再失败一次"
    assert "等待数据源发布" in reason and "2026-12-10" in reason
    assert calls == ["etf"], "该问一次源，而不是凭本地缺文件直接判"


def test_market_data_reruns_as_soon_as_the_etf_source_publishes(tmp_path, monkeypatch):
    """负控：源已发当日 → 立刻补跑（否则上面那条可以用「恒不跑」通过）。"""
    _due_env(monkeypatch, expected="2026-12-11", stale_ids={"etf"},
             probe_latest="2026-12-11")
    item = daily_pipeline._market_data_reconciler_item(_repo(tmp_path), capset=None)

    assert item.due()[0] is True


def test_market_data_reruns_when_the_daily_itself_is_behind(tmp_path, monkeypatch):
    """负控：个股日K 也落后 → 不走探测，直接补跑。

    个股缺当日是真缺（不是源没发），让它等 ETF 的探测结果就是把真问题一起压住。
    """
    calls = _due_env(monkeypatch, expected="2026-12-11", stale_ids={"daily", "etf"},
                     probe_latest="2026-12-10")
    item = daily_pipeline._market_data_reconciler_item(_repo(tmp_path), capset=None)

    assert item.due()[0] is True
    assert calls == [], "日K都在落后时不该把判据交给 ETF 探测"


def test_market_data_reruns_when_the_etf_probe_is_unavailable(tmp_path, monkeypatch):
    """负控：探测判不了 → 去补跑，不拿「探测失败」当「可以等」的理由。"""
    _due_env(monkeypatch, expected="2026-12-11", stale_ids={"etf"}, probe_latest=None)
    item = daily_pipeline._market_data_reconciler_item(_repo(tmp_path), capset=None)

    assert item.due()[0] is True


def test_market_data_waits_when_only_the_index_source_has_not_published(tmp_path, monkeypatch):
    """只差指数时问的是**指数**源，不是拿早已发布的 ETF 探测结果放行全量重跑。"""
    calls = _due_env(
        monkeypatch, expected="2026-12-11", stale_ids={"index"},
        probe_map={"etf": "2026-12-11", "index": "2026-12-10"},
    )
    item = daily_pipeline._market_data_reconciler_item(_repo(tmp_path), capset=None)

    due, reason = item.due()

    assert due is False
    assert "等待数据源发布 2026-12-11" in reason and "指数" in reason
    assert calls == ["index"], "只有指数落后时不该去问 ETF 的发布状态"


def test_market_data_waits_until_both_etf_and_index_are_published(tmp_path, monkeypatch):
    """ETF 已发、指数未发 → 仍要等（否则指数那一半注定再失败一次）。"""
    calls = _due_env(
        monkeypatch, expected="2026-12-11", stale_ids={"etf", "index"},
        probe_map={"etf": "2026-12-11", "index": "2026-12-10"},
    )
    item = daily_pipeline._market_data_reconciler_item(_repo(tmp_path), capset=None)

    due, reason = item.due()

    assert due is False and "指数" in reason
    assert calls == ["etf", "index"]

    # 负控：两个源都发了 → 立刻补
    _due_env(
        monkeypatch, expected="2026-12-11", stale_ids={"etf", "index"},
        probe_map={"etf": "2026-12-11", "index": "2026-12-11"},
    )
    item2 = daily_pipeline._market_data_reconciler_item(_repo(tmp_path), capset=None)
    assert item2.due()[0] is True


def test_pipeline_skips_late_parts_when_source_not_published(tmp_path, monkeypatch):
    """15:35 主管道遇到源未发布的 ETF/指数：不拉旧日期，留给 market_data 尾部。"""
    from datetime import date
    from types import SimpleNamespace

    from app.services import index_sync, market_publish

    calls: list[str] = []

    def _probe(part, capset=None, *, refresh=False):
        calls.append(part)
        return "2026-12-16"

    def _boom(*args, **kwargs):
        raise AssertionError("源未发布时不应拉取指数/ETF 日K")

    monkeypatch.setattr(market_publish, "latest_published", _probe)
    monkeypatch.setattr(index_sync, "sync_and_persist_index_daily", _boom)
    monkeypatch.setattr(index_sync, "sync_and_persist_etf_daily", _boom)
    caps = SimpleNamespace(has=lambda _cap: True)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))

    out = daily_pipeline._sync_index_etf_daily(
        repo, caps, date(2026, 12, 17),
        pull_index=True, pull_etf=True, probe_publish=True,
        emit=lambda *a, **k: None,
    )

    assert out["skipped"] is True
    assert out["deferred_parts"] == ["index", "etf"]
    assert calls == ["index", "etf"]
