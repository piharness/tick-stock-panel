"""龙虎榜每日增量落盘测试 (不依赖真实网络)。

守的是这条链路上最容易复发的一个坑: **当日不落盘**。
在线路径 get_dragon_tiger 只在 trade_date < today 时写缓存, 拉「今天」永远不写,
所以「每天都跑、每天都绿, 但今天永远没缓存」。这组测试钉住三件事:
- pull_latest 在 actual == today 时**确实**写出当日缓存 (在线路径不会)
- 服务端未发布时 is_expected_day 为 False —— 判据不能是 state
- 缓存写失败必须报 store_failed, 不能当成功

日期用 2026-08-26/27/28 (与 test_dragon_tiger.py 同一批绝对日期)。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
import pytest

from app.jobs import daily_pipeline as dp
from app.plugins.fuyao.client import FuyaoError
from app.services import dragon_tiger as dt

TODAY = date(2026, 8, 28)


def _mk_days(data_dir: Path, *days: str) -> None:
    for d in days:
        (data_dir / "kline_daily" / f"date={d}").mkdir(parents=True, exist_ok=True)


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    _mk_days(tmp_path, "2026-08-26", "2026-08-27", "2026-08-28")
    return tmp_path


class _FakeProvider:
    """serve: 服务端「最新已发布交易日」; 请求晚于它 ⇒ 未发布 (FuyaoError)。

    真实接口的行为是「显式传未来日 / 未发布日报 code=1002」, 而省略 date 时返回
    最近已发布日 —— 两个分支都要能被测到, 所以这里按日期判而不是固定返回。
    fail=True 时一律抛错; fail_explicit 指定某日必失败 (模拟非交易日)。
    """

    def __init__(self, serve: str = "2026-08-28", fail: bool = False,
                 fail_explicit: str | None = None):
        self.serve = serve
        self.fail = fail
        self.fail_explicit = fail_explicit
        self.calls: list[tuple] = []

    def dragon_tiger(self, board_type: str, date: str | None) -> dict:
        self.calls.append((board_type, date))
        if self.fail:
            raise FuyaoError("code=3002: 未就绪")
        if self.fail_explicit is not None and date == self.fail_explicit:
            raise FuyaoError("code=1002: date must be an A-share trading day")
        trade_date = date or self.serve
        if trade_date > self.serve:
            raise FuyaoError("code=1002: date must be an A-share trading day")
        return {
            "trade_date": trade_date,
            "count": 1,
            "stock_count": 1,
            "stock_items": [
                {"thscode": "600519.SH", "ticker": "600519", "name": "贵州茅台",
                 "change": 0.05, "net_value": 1.5e8},
            ],
            "hot_money_items": [
                {"name": "宁波桑田路", "buying": 1.9e8,
                 "rows": [{"thscode": "600519.SH", "name": "贵州茅台",
                           "hot_money_item_net_value": 1.2e8}]},
            ],
        }


def _use_provider(monkeypatch, provider) -> _FakeProvider:
    monkeypatch.setattr(dt, "_provider", lambda: provider)
    return provider


def _cache(data_dir: Path, iso: str) -> Path:
    return data_dir / "dragon_tiger" / f"date={iso}.json"


# ---- pull_latest: 当日也要落盘 (在线路径不会) ----

def test_pull_latest_writes_today_cache(data_dir, monkeypatch):
    provider = _use_provider(monkeypatch, _FakeProvider(serve="2026-08-28"))
    res = dt.pull_latest(data_dir, TODAY)

    assert res["state"] == "ok"
    assert res["is_expected_day"] is True
    assert res["stocks"] == 1 and res["seats"] == 1
    # **必须显式带目标日**: 省略 date 时服务端返回的「最近已发布日」实测滞后一个交易日
    # (2026-12-07 20:44 省略 date 仍是 12-04, 显式 12-07 能取到当日 81 只),
    # 靠默认值做增量 ⇒ 每天写不到今天、每天一条「未发布」告警。
    assert provider.calls[:3] == [("all", "2026-08-28"), ("org", "2026-08-28"),
                                 ("hot_money", "2026-08-28")]
    # 紧随其后是「补上一交易日空缺」(fixture 里 08-27 未缓存), 也是显式日期
    assert provider.calls[3:] == [("all", "2026-08-27"), ("org", "2026-08-27"),
                                  ("hot_money", "2026-08-27")]
    assert _cache(data_dir, "2026-08-28").exists()
    assert dt.has_cache(data_dir, TODAY)

    payload = json.loads(_cache(data_dir, "2026-08-28").read_text(encoding="utf-8"))
    assert payload["state"] == "ok"
    assert payload["trade_date"] == "2026-08-28"
    assert payload["requested_date"] == "2026-08-28"
    assert payload["all"]["stock_items"][0]["thscode"] == "600519.SH"


def test_pull_latest_falls_back_to_recent_published_day(data_dir, monkeypatch):
    """目标日未发布 (code=1002) ⇒ 回退一次取最近已发布日, 不能直接判 no_data。

    回退分支是漏日的唯一自愈路径: 未发布那天至少把 D-1 补进缓存, 否则那一天
    过了 fuyao 一年窗口就永久缺失。
    """
    provider = _use_provider(
        monkeypatch, _FakeProvider(serve="2026-08-27", fail_explicit="2026-08-28"))
    res = dt.pull_latest(data_dir, TODAY)

    assert res["state"] == "ok"
    assert res["trade_date"] == "2026-08-27"
    assert res["is_expected_day"] is False
    # 三榜顺序拉, 第一榜失败即中断 → 只有一次显式尝试, 之后整轮回退到「服务端自取」
    assert provider.calls[0] == ("all", "2026-08-28")
    assert provider.calls[1:] == [("all", None), ("org", None), ("hot_money", None)]
    assert _cache(data_dir, "2026-08-27").exists()
    assert not _cache(data_dir, "2026-08-28").exists()


def test_pull_latest_backfills_prev_day_gap(data_dir, monkeypatch):
    """目标日入库后补上一交易日的空缺。

    旧实现每天靠「省略 date 拿 D-1」顺手把上一天写一遍, 改显式后这条副作用没了;
    某天两次尝试都赶上未发布, 那天就再没人写。这里把它钉成显式补一次。
    """
    _use_provider(monkeypatch, _FakeProvider(serve="2026-08-28"))
    assert not _cache(data_dir, "2026-08-27").exists()

    res = dt.pull_latest(data_dir, TODAY)

    assert res["is_expected_day"] is True
    assert _cache(data_dir, "2026-08-28").exists()
    assert _cache(data_dir, "2026-08-27").exists()


def test_online_path_still_does_not_cache_today(data_dir, monkeypatch):
    """对照: 同一个 provider, 走 get_dragon_tiger 不会产生当日缓存。

    这条不是重复覆盖, 而是把「为什么必须另开一条路径」钉在测试里 ——
    若将来有人把 pull_latest 合并回 get_dragon_tiger, 上面那条会跟着变绿。
    """
    _use_provider(monkeypatch, _FakeProvider(serve="2026-08-28"))
    monkeypatch.setattr(dt, "cn_today", lambda: TODAY)  # 2026-08-28 就是「今天」
    out = dt.get_dragon_tiger(data_dir, TODAY)

    assert out["state"] == "ok"
    assert not _cache(data_dir, "2026-08-28").exists()


def test_pull_latest_flags_unpublished_server_date(data_dir, monkeypatch):
    """服务端仍返回上一交易日 → state 依旧 ok, 但 is_expected_day=False。"""
    _use_provider(monkeypatch, _FakeProvider(serve="2026-08-27"))
    res = dt.pull_latest(data_dir, TODAY)

    assert res["state"] == "ok"
    assert res["is_expected_day"] is False
    assert res["trade_date"] == "2026-08-27"
    assert _cache(data_dir, "2026-08-27").exists()
    assert not _cache(data_dir, "2026-08-28").exists()


def test_pull_latest_without_provider(data_dir, monkeypatch):
    monkeypatch.setattr(dt, "_provider", lambda: None)
    assert dt.pull_latest(data_dir, TODAY)["state"] == "source_unavailable"


def test_pull_latest_fetch_failure_is_not_ok(data_dir, monkeypatch):
    _use_provider(monkeypatch, _FakeProvider(fail=True))
    res = dt.pull_latest(data_dir, TODAY)
    assert res["state"] == "no_data"
    assert not _cache(data_dir, "2026-08-28").exists()


def test_pull_latest_store_failure_is_reported(data_dir, monkeypatch):
    """拉到了但写不下去 ⇒ store_failed, 不能吞成 ok (漏一天不可回补)。"""
    _use_provider(monkeypatch, _FakeProvider())

    def boom(path, payload):
        raise OSError("disk full")

    monkeypatch.setattr(dt, "_store_cache", boom)
    res = dt.pull_latest(data_dir, TODAY)
    assert res["state"] == "store_failed"
    assert "disk full" in res["message"]


# ---- 调度任务: 幂等 + 不抛 ----

class _Repo:
    def __init__(self, data_dir: Path):
        self.store = type("S", (), {"data_dir": data_dir})()


@pytest.fixture()
def trading(monkeypatch):
    """把 job 的交易日判定钉成「是交易日」, 避免测试触发真实探测链。"""
    monkeypatch.setattr(dp, "_is_trading_day", lambda: True)


def test_job_skips_when_today_cached(data_dir, trading, monkeypatch):
    monkeypatch.setattr("app.market_time.cn_today", lambda: TODAY)
    _cache(data_dir, "2026-08-28").parent.mkdir(parents=True, exist_ok=True)
    _cache(data_dir, "2026-08-28").write_text("{}", encoding="utf-8")
    provider = _use_provider(monkeypatch, _FakeProvider())

    dp._run_dragon_tiger_pull(_Repo(data_dir))
    assert provider.calls == []  # 不重复打接口


def test_job_pulls_today(data_dir, trading, monkeypatch):
    monkeypatch.setattr("app.market_time.cn_today", lambda: TODAY)
    _use_provider(monkeypatch, _FakeProvider(serve="2026-08-28"))

    assert dp._run_dragon_tiger_pull(_Repo(data_dir)) is True
    assert _cache(data_dir, "2026-08-28").exists()


def test_job_never_raises(data_dir, trading, monkeypatch):
    """任何异常都不得冒泡到调度器 (否则 job 会被 APScheduler 停用)。"""
    def boom(*a, **kw):
        raise RuntimeError("unexpected")

    monkeypatch.setattr("app.market_time.cn_today", lambda: TODAY)
    monkeypatch.setattr(dt, "pull_latest", boom)
    assert dp._run_dragon_tiger_pull(_Repo(data_dir)) is False  # 不抛, 且如实报「没入库」


def test_job_skips_on_holiday(data_dir, monkeypatch):
    """休市日不空打接口, 也不该留下「今日未发布」的告警。"""
    monkeypatch.setattr("app.market_time.cn_today", lambda: TODAY)
    monkeypatch.setattr(dp, "_is_trading_day", lambda: False)
    provider = _use_provider(monkeypatch, _FakeProvider())

    dp._run_dragon_tiger_pull(_Repo(data_dir))
    assert provider.calls == []


# ---- 告警升级: 没拿到「今天」就得留痕 ----

def _capture_alerts(monkeypatch) -> list:
    """替换 alert_store.append 捕获留痕, 隔离真实落盘。"""
    captured: list = []
    monkeypatch.setattr("app.services.alert_store.append",
                        lambda data_dir, ev: captured.append((data_dir, ev)))
    return captured


def test_job_escalates_when_unpublished(data_dir, trading, monkeypatch):
    """未发布(state=ok 但 is_expected_day=False)必须留痕 —— 这正是 11-26/27 的坑。"""
    monkeypatch.setattr("app.market_time.cn_today", lambda: TODAY)
    _use_provider(monkeypatch, _FakeProvider(serve="2026-08-27"))  # 服务端仍是上一交易日
    captured = _capture_alerts(monkeypatch)

    dp._run_dragon_tiger_pull(_Repo(data_dir))

    assert len(captured) == 1
    ev = captured[0][1]
    assert ev["source"] == "dragon_tiger"
    assert ev["type"] == "pull_miss"
    assert ev["severity"] == "warning"
    assert ev.get("notify") is True
    assert "未发布" in ev["message"]
    assert "2026-08-27" in ev["message"]  # 服务端返回的旧日
    assert "backfill_dragon_tiger.py --today" in ev["message"]


def test_job_escalates_on_fetch_failure(data_dir, trading, monkeypatch):
    """上游失败(no_data)也要留痕, 且消息里带补采命令。"""
    monkeypatch.setattr("app.market_time.cn_today", lambda: TODAY)
    _use_provider(monkeypatch, _FakeProvider(fail=True))
    captured = _capture_alerts(monkeypatch)

    dp._run_dragon_tiger_pull(_Repo(data_dir))

    assert len(captured) == 1
    ev = captured[0][1]
    assert ev["type"] == "pull_miss"
    assert ev.get("notify") is True
    assert "no_data" in ev["message"]
    assert "backfill_dragon_tiger.py --today" in ev["message"]


def test_job_no_alert_on_success(data_dir, trading, monkeypatch):
    """当日正常入库不得产生告警。"""
    monkeypatch.setattr("app.market_time.cn_today", lambda: TODAY)
    _use_provider(monkeypatch, _FakeProvider(serve="2026-08-28"))
    captured = _capture_alerts(monkeypatch)

    dp._run_dragon_tiger_pull(_Repo(data_dir))

    assert captured == []


def test_job_no_alert_when_source_unavailable(data_dir, trading, monkeypatch):
    """fuyao 未配置(source_unavailable)是良性跳过, 不是告警。"""
    monkeypatch.setattr("app.market_time.cn_today", lambda: TODAY)
    monkeypatch.setattr(dt, "_provider", lambda: None)
    captured = _capture_alerts(monkeypatch)

    dp._run_dragon_tiger_pull(_Repo(data_dir))

    assert captured == []


# ---- 告警生命周期: 缺口是「状态」不是「事件」 ----

def _dragon_alerts(data_dir) -> list[dict]:
    from app.services import alert_store

    return [e for e in alert_store.list_recent(data_dir)
            if e.get("source") == "dragon_tiger"]


def test_job_keeps_single_alert_for_same_gap(data_dir, trading, monkeypatch):
    """19:10 主跑与 20:40 重试是同一缺口的两次尝试, 只能留一条。

    修前 alerts.jsonl 每天两行、挂满 7 天: 数据第二天补上了, 页面还在说未入库。
    """
    monkeypatch.setattr("app.market_time.cn_today", lambda: TODAY)
    _use_provider(monkeypatch, _FakeProvider(serve="2026-08-27"))

    dp._run_dragon_tiger_pull(_Repo(data_dir))
    dp._run_dragon_tiger_pull(_Repo(data_dir))

    rows = _dragon_alerts(data_dir)
    assert len(rows) == 1
    assert rows[0]["type"] == "pull_miss"
    # 缺口已推过一次, 重试那次不再离屏打扰
    assert rows[0]["notify"] is False


def test_job_clears_miss_alert_after_success(data_dir, trading, monkeypatch):
    """缺口自愈后必须收回告警 —— 否则监控中心永远挂着几天前的「未入库」。"""
    from app.services import alert_store

    monkeypatch.setattr("app.market_time.cn_today", lambda: TODAY)
    alert_store.append(data_dir, {
        "source": "dragon_tiger", "type": "pull_miss", "ts": 1,
        "severity": "warning", "message": "旧缺口",
    })
    _use_provider(monkeypatch, _FakeProvider(serve="2026-08-28"))

    dp._run_dragon_tiger_pull(_Repo(data_dir))

    assert _dragon_alerts(data_dir) == []
    # 别的来源不得被一并抹掉
    assert [e for e in alert_store.list_recent(data_dir)
            if e.get("source") == "paper"] == []


# ---- 收敛循环项（取代 19:10 主跑 + 20:40 兜底两个固定时刻）----

class _Sched:
    """只实现 start_scheduler 用到的那部分接口（不 start）。"""

    def __init__(self):
        self.jobs: list[dict] = []

    def add_job(self, fn, **kw):
        self.jobs.append({"fn": fn, **kw})

    def get_job(self, job_id):
        return next((j for j in self.jobs if j["id"] == job_id), None)

    def remove_job(self, job_id):
        self.jobs[:] = [j for j in self.jobs if j["id"] != job_id]


def test_reconciler_item_judges_todays_cache(data_dir, trading, monkeypatch):
    """判据是「今天这份缓存到底在不在」，不是「job 跑过没有」。"""
    monkeypatch.setattr("app.market_time.cn_today", lambda: TODAY)
    item = dp._dragon_tiger_reconciler_item(_Repo(data_dir))

    assert item.id == "dragon_tiger"
    assert item.verify() is False
    _cache(data_dir, "2026-08-28").parent.mkdir(parents=True, exist_ok=True)
    _cache(data_dir, "2026-08-28").write_text("{}", encoding="utf-8")
    assert item.verify() is True


def test_reconciler_item_only_due_inside_the_disclosure_window(data_dir, trading, monkeypatch):
    """19:10 之前不打接口（披露更早是偶然），23:30 之后不再试（留缺口等次日补采）。"""
    from datetime import datetime

    item = dp._dragon_tiger_reconciler_item(_Repo(data_dir))
    cases = [
        ((19, 9), False), ((19, 10), True), ((20, 40), True), ((23, 31), False),
    ]
    for (hour, minute), expected in cases:
        fake = datetime(2026, 8, 28, hour, minute)  # 周五
        monkeypatch.setattr(dp, "cn_now", lambda fake=fake: fake)
        assert item.due()[0] is expected, (hour, minute)


def test_reconciler_item_gives_up_on_weekend(data_dir, monkeypatch):
    monkeypatch.setattr(dp, "cn_now", lambda: __import__("datetime").datetime(2026, 8, 29, 20, 0))
    item = dp._dragon_tiger_reconciler_item(_Repo(data_dir))
    assert item.due() == (False, "周末")


def test_start_scheduler_has_no_dragon_tiger_cron(data_dir, monkeypatch):
    """两个固定时刻必须真的从调度器里消失 —— 只加 item 不撤 cron 就是双份触发。"""
    from app.services import preferences

    monkeypatch.setattr(preferences, "get_pipeline_schedule", lambda: {"hour": 15, "minute": 35})
    monkeypatch.setattr(preferences, "get_instruments_schedule", lambda: {"hour": 9, "minute": 10})
    monkeypatch.setattr(preferences, "get_depth_finalize_time", lambda: {"hour": 15, "minute": 2})
    monkeypatch.setattr(preferences, "get_review_schedule",
                        lambda: {"enabled": False, "hour": 15, "minute": 40})

    sched = _Sched()
    sched.start = lambda: None
    monkeypatch.setattr(dp, "AsyncIOScheduler", lambda **kw: sched)

    dp.start_scheduler(_Repo(data_dir), capset=object())

    ids = [j["id"] for j in sched.jobs]
    assert "dragon_tiger_daily" not in ids
    assert "dragon_tiger_daily_retry" not in ids
    # 收敛循环本身必须在调度器里 —— 龙虎榜现在挂在它身上。
    assert dp.RECONCILER_JOB_ID in ids
