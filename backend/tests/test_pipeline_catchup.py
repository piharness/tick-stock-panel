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
