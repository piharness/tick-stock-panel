"""间隔制拉取的重启守卫 —— 「每日一次」不能变成「每次重启一次」。

2026-12-02 之前: `_run_iteration` 的间隔制分支无条件先拉一次（原文写着「启用即
拉取，让用户立刻看到生效」）。那句话只在**首次启用**时成立。本仓一天重启 11–37 次，
而内置预设是 1440 分钟 + 逐板块 fanout（单轮几百个请求）—— 于是上游看到的是每天
几十轮全量扫描，`last_run` 也被一路覆写成「刚刚」，页面上永远显示「刚刚更新过」。

守卫的判据只用**成功**的那次: 失败（error）与「不在时间窗口内」（skipped）都该在
重启后立刻重试 —— 把它们当成「刚拉过」等于把一次失败钉死一整天。
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.services import ext_pull
from app.services.ext_data import ExtConfig, ExtConfigStore, ExtField, PullConfig

T0 = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)


class _Clock(datetime):
    """now() 跟随固定时钟；其余行为继承真 datetime。"""

    current = T0

    @classmethod
    def now(cls, tz=None):
        moment = cls.current.astimezone(tz) if tz else cls.current
        return cls(moment.year, moment.month, moment.day, moment.hour,
                   moment.minute, moment.second, moment.microsecond, moment.tzinfo)


async def _run_once(tmp_path, monkeypatch, *, last_run=None, last_status=None,
                    minutes=1440):
    """把调度器跑一轮间隔制分支，返回 (是否真拉了, 落盘后的配置)。"""
    store = ExtConfigStore(tmp_path)
    store.upsert(ExtConfig(
        id="demo", label="demo", mode="snapshot",
        fields=[ExtField("symbol")],
        pull=PullConfig(
            url="https://x.test/d", enabled=True, schedule_minutes=minutes,
            last_run=last_run, last_status=last_status,
        ),
    ), keep_strategy_cache=True)

    pulls: list[str] = []

    async def fake_fetch_ingest(config, data_dir, **_kw):
        pulls.append(config.id)
        return 3, "2026-03-02"

    monkeypatch.setattr(ext_pull, "fetch_and_ingest", fake_fetch_ingest)
    monkeypatch.setattr(ext_pull, "datetime", _Clock)
    _Clock.current = T0

    async def fake_sleep(_seconds):
        # 只睡一个分片就收工，避免真等 24 小时
        scheduler._running = False

    monkeypatch.setattr(ext_pull.asyncio, "sleep", fake_sleep)

    scheduler = ext_pull.PullScheduler()
    scheduler._running = True
    scheduler._data_dir = tmp_path

    await scheduler._run_iteration(store.get("demo"))

    return pulls, ExtConfigStore(tmp_path).get("demo")


# ── 守卫：重启后不重拉 ───────────────────────────────────────────────

async def test_restart_within_the_interval_does_not_pull_again(tmp_path, monkeypatch):
    """10 分钟前刚成功拉过、间隔 24h → 进程重启不该再拉一遍。"""
    pulls, saved = await _run_once(
        tmp_path, monkeypatch,
        last_run=(T0 - timedelta(minutes=10)).isoformat(), last_status="success",
    )

    assert pulls == [], "重启后又全量重拉了一遍 —— fanout 会按重启次数翻倍"
    # 下次运行时间仍要给出（页面靠它显示「几点会更新」）
    assert saved.pull.next_run is not None
    assert saved.pull.next_run > T0.isoformat()


async def test_restart_after_the_interval_does_pull(tmp_path, monkeypatch):
    """距上次成功已超过间隔（停机一整天）→ 立刻拉。负控: 守卫不能把该拉的也挡住。"""
    pulls, _saved = await _run_once(
        tmp_path, monkeypatch,
        last_run=(T0 - timedelta(hours=25)).isoformat(), last_status="success",
    )

    assert pulls == ["demo"]


# ── 该重试的仍然重试 ─────────────────────────────────────────────────

async def test_restart_after_a_failure_retries(tmp_path, monkeypatch):
    """上一次是失败 → 重启后立刻重试，不许把失败当成「刚拉过」。"""
    pulls, _saved = await _run_once(
        tmp_path, monkeypatch,
        last_run=(T0 - timedelta(minutes=1)).isoformat(), last_status="error",
    )

    assert pulls == ["demo"]


async def test_restart_after_an_out_of_window_skip_retries(tmp_path, monkeypatch):
    """上一次是「不在时间窗口内」的跳过 → 同样不算拉过。"""
    pulls, _saved = await _run_once(
        tmp_path, monkeypatch,
        last_run=(T0 - timedelta(minutes=1)).isoformat(), last_status="skipped",
    )

    assert pulls == ["demo"]


async def test_first_enable_still_pulls_immediately(tmp_path, monkeypatch):
    """从未拉过（新建/刚启用）→ 立即拉，保留「启用即生效」。"""
    pulls, _saved = await _run_once(tmp_path, monkeypatch, last_run=None, last_status=None)

    assert pulls == ["demo"]


# ── 判据函数本身 ─────────────────────────────────────────────────────

@pytest.mark.parametrize("last_status,last_run,expected", [
    ("success", (T0 - timedelta(minutes=5)).isoformat(), 300.0),
    ("success", None, None),
    ("error", (T0 - timedelta(minutes=5)).isoformat(), None),
    ("skipped", (T0 - timedelta(minutes=5)).isoformat(), None),
    ("success", "not-a-date", None),
    ("success", "2026-03-02T09:55:00", 300.0),      # 无时区按 UTC
    ("success", (T0 + timedelta(hours=1)).isoformat(), 0.0),  # 时钟回拨 → 当作刚拉过
])
def test_seconds_since_last_success(last_status, last_run, expected):
    pull = PullConfig(url="https://x", last_run=last_run, last_status=last_status)
    age = ext_pull._seconds_since_last_success(pull, now=T0)
    if expected is None:
        assert age is None
    else:
        assert age == pytest.approx(expected)
