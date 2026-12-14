"""阶段词汇表的唯一性契约。

`app/jobs/stages.py` 是「阶段 → 中文名 → 归属卡片」的唯一来源。这一组守两件事：

1. 后端源码里出现的每个阶段字面量都已登记 —— 否则页面会退回显示 `pipeline:sync_index`
   这类内部标识，数据卡片的阶段高亮也不会亮。
2. 任务记录（含旧记录）都能拿到展示三件套 —— 旧记录没有落 `stage_label`，`_summary`
   必须按 `stage` 现算，而不是让前端去猜。
"""
from __future__ import annotations

import re
from pathlib import Path

from app.jobs.stages import PIPELINE_PREFIX, STAGES, skipped_cards, stage_cards, stage_key, stage_spec

ROOT = Path(__file__).resolve().parents[1]

#: 会发出阶段名的源码。新增发出点请加进来 —— 漏掉的文件等于漏掉契约。
EMITTERS = [
    "app/jobs/daily_pipeline.py",
    "app/services/maintenance.py",
    "app/services/extend_history.py",
    "app/services/minute_fill.py",
    "app/services/five_min_fill.py",
    "app/api/pipeline.py",
]

#: 只认纯字面量（f-string 里的变量由各自调用点负责归一，不在这里断言）。
_STAGE_LITERAL = re.compile(r'\b(?:emit|progress|on_progress)\(\s*"([a-z0-9][a-z0-9_]*)"')
#: `run_analysis_script(..., stage="etf_watch")` 这种「阶段即任务名」的写法
_STAGE_KWARG = re.compile(r'\bstage="([a-z0-9][a-z0-9_]*)"')


def test_every_emitted_stage_is_registered():
    missing: dict[str, list[str]] = {}
    for rel in EMITTERS:
        path = ROOT / rel
        if not path.exists():
            continue
        source = path.read_text(encoding="utf-8")
        names = _STAGE_LITERAL.findall(source) + _STAGE_KWARG.findall(source)
        for name in names:
            if name not in STAGES:
                missing.setdefault(rel, []).append(name)
    assert not missing, f"这些阶段没有登记到 app/jobs/stages.py: {missing}"


def test_pipeline_prefix_is_normalised():
    assert stage_key(f"{PIPELINE_PREFIX}sync_daily") == "sync_daily"
    assert stage_key("sync_daily") == "sync_daily"
    spec = stage_spec(f"{PIPELINE_PREFIX}sync_index")
    assert spec.label == "同步指数/ETF 日K"
    # 一条 emit 驱动两张卡: 指数与 ETF（kline_index_daily + kline_etf_daily）
    assert spec.card == ("index_daily", "etf")
    assert stage_cards("pipeline:sync_index") == ["index_daily", "etf"]
    assert stage_cards("sync_daily") == ["daily"]
    assert stage_cards("done") == []


def test_unknown_stage_degrades_to_raw_name():
    """没登记也不能崩/不能空：按原样显示，同时留一条告警（由模块负责只报一次）。"""
    spec = stage_spec("brand_new_stage")
    assert spec.label == "brand_new_stage"
    assert spec.card is None


def test_skipped_cards_dedupes_and_keeps_order():
    assert skipped_cards(["sync_adj", "regime", "sync_adj"]) == ["adj_factor", "regime"]
    assert skipped_cards(["sync_index"]) == ["index_daily", "etf"]
    assert skipped_cards(["sync_index", "sync_daily"]) == ["index_daily", "etf", "daily"]
    assert skipped_cards([]) == []


def test_summary_fills_stage_display_for_old_records():
    """旧任务文件没有 stage_label/stage_card，读取时必须现算 —— 历史面板也要能看。"""
    from app.services.pipeline_jobs import _summary

    old = {
        "id": "x", "kind": "pipeline", "status": "running", "stage": "pipeline:sync_index",
        "progress": 51, "stage_pct": 0, "started_at": None, "finished_at": None,
        "duration_s": None, "result": None, "error": None,
    }
    out = _summary(old)
    assert out["stage_key"] == "sync_index"
    assert out["stage_label"] == "同步指数/ETF 日K"
    assert out["stage_card"] == "index_daily"
    # 旧记录没有多卡列表, 现算把 ETF 也补上 —— 否则历史面板只亮指数不亮 ETF
    assert out["stage_cards"] == ["index_daily", "etf"]


def test_summary_keeps_written_display_fields():
    from app.services.pipeline_jobs import _summary

    new = {
        "id": "x", "kind": "pipeline", "status": "running", "stage": "pipeline:sync_daily",
        "stage_key": "sync_daily", "stage_label": "同步日 K", "stage_card": "daily",
        "stage_cards": ["daily"],
        "progress": 10, "stage_pct": 0, "started_at": None, "finished_at": None,
        "duration_s": None, "result": None, "error": None,
    }
    out = _summary(new)
    assert out["stage_label"] == "同步日 K"
    assert out["stage_card"] == "daily"
    assert out["stage_cards"] == ["daily"]


def test_dynamic_clear_stages_have_labels():
    """清库按目录上报（clear:kline_daily …），动态阶段族也要有可读名字。"""
    assert stage_spec("clear:kline_daily").label == "清除 kline_daily"
    assert stage_spec("clear").label == "清除数据"
