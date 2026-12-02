"""盘后兜底补跑: 15:35 那次被打断时, 20:40 按数据状态判断要不要补。

判据必须是**数据状态**而不是 JobStore 记录 —— 记录只说明「跑过」, 不说明「齐了」。
2026-11-30 当天 15:35 / 16:47 两次管道都被超时杀死, 两次都留有 failed 记录但当天
useful 数据一天没进; 若兜底只看记录, 会认为「今天跑过了」而跳过。

2026-12-02: 判据收回维护页那一份（`maintenance.status().domains[0]`）。旧实现只看
`kline_daily_enriched/date=今天/part.parquet` **在不在**, 两头都会错:

- 实时行情路径会在全市场 enriched 生成前先建一个「只有几只自选」的当日分区
  （`_prune_partial_enriched_partitions` 就是为它存在的）, 文件在、内容不是;
- 「enriched 到了、ETF/指数停在昨天」它完全看不见 —— 那正是 2026-11-24 维护页
  说「落后」、这里说「已齐」的那次分歧。两份判据并存时, 错的一定是看得少的那份。
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import polars as pl

from app.jobs import daily_pipeline
from app.market_time import cn_today
from app.services import maintenance, preferences, regime_builder


def _repo(tmp_path):
    return SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))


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
            {"id": "handbook", "label": "投资手册", "stale": False, "detail": "ok"},
        ],
    }


# ── 判据只有一个来源 ────────────────────────────────────────────────

def test_catchup_defers_to_the_maintenance_kline_domain(monkeypatch):
    """判据就是维护页那一个布尔 —— 不在这里复制第二份。"""
    monkeypatch.setattr(maintenance, "status", lambda _d: _status(stale=True))
    monkeypatch.setattr(daily_pipeline._prefs, "get_pipeline_regime_enabled", lambda: False)
    assert daily_pipeline._pipeline_catchup_needed(_repo(Path("/nonexistent"))) is True

    monkeypatch.setattr(maintenance, "status", lambda _d: _status(stale=False))
    assert daily_pipeline._pipeline_catchup_needed(_repo(Path("/nonexistent"))) is False


def test_catchup_sees_half_a_pipeline_not_just_the_enriched_file(tmp_path, monkeypatch):
    """当日 enriched 在、ETF 停在昨天 → 仍要补（旧判据在这里说「已齐」）。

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

    assert daily_pipeline._pipeline_catchup_needed(_repo(tmp_path)) is True


def test_catchup_stays_quiet_when_every_table_reached_today(tmp_path, monkeypatch):
    """四张产物都到当日 → 不补。负控: 没有它, 上面那条可以用「永远返回 True」通过。"""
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

    assert daily_pipeline._pipeline_catchup_needed(_repo(tmp_path)) is False


def test_catchup_fails_safe_when_the_audit_is_unavailable(tmp_path, monkeypatch):
    """体检不可用（phase=unknown）→ 不判定为缺失, 不跑付费管道。

    与维护页的 fail-closed 相反, 是有意的: 页面要提示人去补, 定时任务不该替人做
    「再跑一遍 33–73 分钟」这个决定。旧实现在这里会因为 enriched 缺失而返回 True。
    """
    monkeypatch.setattr(maintenance, "audit_snapshot", lambda **_k: None)
    monkeypatch.setattr(maintenance, "_active_job", lambda: None)
    monkeypatch.setattr(maintenance, "_last_job", lambda: None)
    maintenance.reset_cache()
    monkeypatch.setattr(daily_pipeline._prefs, "get_pipeline_regime_enabled", lambda: False)

    assert daily_pipeline._pipeline_catchup_needed(_repo(tmp_path)) is False


def test_catchup_needed_when_regime_behind(tmp_path, monkeypatch):
    """行情齐了但 regime 还停在上一交易日 → 仍要补（regime 是软失败, 不会自愈）。

    regime 不在维护页的四张产物里, 所以它是这一层唯一的本地追加判据。
    """
    today = cn_today()
    monkeypatch.setattr(daily_pipeline, "cn_today", lambda: today)
    monkeypatch.setattr(maintenance, "status", lambda _d: _status(stale=False))
    monkeypatch.setattr(daily_pipeline._prefs, "get_pipeline_regime_enabled", lambda: True)
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [today - timedelta(days=3)], "state": ["range"], "score": [50.0],
    }))

    assert daily_pipeline._pipeline_catchup_needed(_repo(tmp_path)) is True
