"""盘后兜底补跑: 15:35 那次被打断时, 20:40 按数据状态判断要不要补。

判据必须是**数据状态**而不是 JobStore 记录 —— 记录只说明「跑过」, 不说明「齐了」。
2026-11-30 当天 15:35 / 16:47 两次管道都被超时杀死, 两次都留有 failed 记录但当天
useful 数据一天没进; 若兜底只看记录, 会认为「今天跑过了」而跳过。
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import polars as pl

from app.jobs import daily_pipeline
from app.services import regime_builder


def _repo(tmp_path):
    return SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))


def _touch_enriched(tmp_path, ds: date) -> None:
    d = tmp_path / "kline_daily_enriched" / f"date={ds}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "part.parquet").write_bytes(b"")


def test_catchup_needed_when_today_partition_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(daily_pipeline, "cn_today", lambda: date(2026, 11, 30))
    monkeypatch.setattr(daily_pipeline._prefs, "get_pipeline_regime_enabled", lambda: False)

    assert daily_pipeline._pipeline_catchup_needed(_repo(tmp_path)) is True

    _touch_enriched(tmp_path, date(2026, 11, 30))
    assert daily_pipeline._pipeline_catchup_needed(_repo(tmp_path)) is False


def test_catchup_needed_when_regime_behind(tmp_path, monkeypatch):
    """enriched 齐了但 regime 还停在上一交易日 → 仍要补(regime 是软失败, 不会自愈)。"""
    monkeypatch.setattr(daily_pipeline, "cn_today", lambda: date(2026, 11, 30))
    monkeypatch.setattr(daily_pipeline._prefs, "get_pipeline_regime_enabled", lambda: True)
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 11, 27)], "state": ["range"], "score": [50.0],
    }))
    _touch_enriched(tmp_path, date(2026, 11, 30))

    assert daily_pipeline._pipeline_catchup_needed(_repo(tmp_path)) is True
