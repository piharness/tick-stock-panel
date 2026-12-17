"""自动化面板 effective config 读模型（2026-12-17 P1/P2 收敛）。"""
from __future__ import annotations

from app.jobs import daily_pipeline as dp
from app.services import maintenance, preferences


def test_automation_switches_exposes_effective_values(monkeypatch):
    monkeypatch.setattr(preferences, "get_pipeline_schedule", lambda: {"hour": 16, "minute": 0})
    monkeypatch.setattr(preferences, "get_instruments_schedule", lambda: {"hour": 9, "minute": 5})
    monkeypatch.setattr(preferences, "get_depth_finalize_time", lambda: {"hour": 15, "minute": 2})
    monkeypatch.setattr(preferences, "get_etf_5min_fill_time", lambda: {"hour": 15, "minute": 40})
    monkeypatch.setattr(preferences, "get_review_schedule", lambda: {"enabled": False, "hour": 17, "minute": 30})
    monkeypatch.setattr(preferences, "get_mining_schedule", lambda: {"mining_schedule_enabled": False})
    monkeypatch.setattr(preferences, "get_alpha_search_schedule", lambda: {"enabled": True, "alpha_search_day": 1})
    monkeypatch.setattr(preferences, "get_guardian_schedule", lambda: {"enabled": False})
    monkeypatch.setattr(preferences, "get_realtime_quotes_enabled", lambda: False)
    monkeypatch.setattr(preferences, "get_minute_refresh_enabled", lambda: False)
    monkeypatch.setattr(preferences, "get_minute_sync_enabled", lambda: True)
    monkeypatch.setattr(preferences, "get_limit_ladder_monitor_enabled", lambda: True)
    monkeypatch.setattr(maintenance, "_analysis_child_memory_limit_bytes", lambda: 4 * 1024 ** 3)

    out = dp.automation_switches()

    assert out["pipeline_schedule"] == {"hour": 16, "minute": 0}
    assert out["instruments_schedule"] == {"hour": 9, "minute": 5}
    assert out["review_schedule"]["enabled"] is False
    assert out["alpha_search_schedule"]["enabled"] is True
    assert out["realtime_quotes_enabled"] is False
    assert out["minute_refresh_enabled"] is False
    assert out["minute_sync_enabled"] is True
    assert out["limit_ladder_monitor_enabled"] is True
    assert out["financial_auto_sync"] is False
    assert out["analysis_memory_limit_gib"] == 4.0


def test_automation_switches_degrades_to_error_dict_on_bad_preference(monkeypatch):
    def boom():
        raise RuntimeError("prefs broken")

    monkeypatch.setattr(preferences, "get_pipeline_schedule", boom)
    out = dp.automation_switches()
    assert "error" in out and "prefs broken" in out["error"]
