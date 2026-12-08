"""AI 问盘记录持久化。

与 ai_market_recaps.json（大盘复盘）/ ai_stock_reports.json（个股）/ 财务报告
三套完全独立：单独文件、字段、上限，互不影响。存储机制委托给共享的
JsonReportStore（原子写 + 实例锁），本模块只固化文件名 / 上限 / id 前缀。

存储位置: data/user_data/ai_qa_records.json（数组，按 created_at 降序）
保留最近 MAX_RECORDS 条；超出自动裁剪最旧的。

每条记录结构:
{
  "id": "aiq_xxx",                    # 唯一 id
  "as_of": "2026-12-08",              # 回答所针对的交易日
  "question": "今天股市的走向有什么猫腻",
  "content": "# ...markdown",         # 回答正文
  "summary": "上/深/创 | 涨5150/跌385 | 涨停86/最高3板",
  "model": "deepseek-v4-pro",         # 生成时的模型（换模型后回看仍能知道是谁答的）
  "created_at": "2026-12-08T12:45:00",
  "context": { ... }                  # meta 里的旁证快照（分组/历史类比）
}

为什么要存 context：回答里会引用「spearman −0.522」「n=52、后 3 日中位 −0.22%」这类数字，
它们来自当时那一刻的数据切片。若不随记录一起存，明天回看时数字对不上页面，
读者会以为是模型编的。
"""
from __future__ import annotations

from app.services.json_report_store import JsonReportStore

MAX_RECORDS = 120

_store = JsonReportStore(
    "ai_qa_records.json", MAX_RECORDS, id_prefix="aiq", id_with_symbol=False,
)


def list_records() -> list[dict]:
    """返回全部记录（按 created_at 降序）。"""
    return _store.list_reports()


def save_record(record: dict) -> dict:
    """新增一条记录并持久化。返回保存后的记录（含 id / created_at）。"""
    return _store.save_report(record)


def delete_record(record_id: str) -> bool:
    """删除指定记录。返回是否删除成功。"""
    return _store.delete_report(record_id)


# ================================================================
# 接续更新：同一条记录追加一段，而不是替换
# ================================================================

def get_record(record_id: str) -> dict | None:
    """按 id 取一条记录。找不到返回 None。"""
    return next((r for r in _store.list_reports() if r.get("id") == record_id), None)


def append_update(record_id: str, update: dict) -> dict | None:
    """给记录追加一段接续更新，返回更新后的记录；记录不存在返回 None。

    追加而不是覆盖，是这一页的硬约束：早盘那段判断必须原文保留，
    否则「早上说了什么」就无从对照，收盘更新会退化成一份新的回答。

    同一时刻重复点击可能追加两段 —— 由调用方按 `session` 去重（前端按钮在
    该 session 已有更新时禁用）。这里不做去重：盘中多次更新是合法用法。
    """
    def _mutate(rec: dict) -> None:
        updates = rec.get("updates")
        if not isinstance(updates, list):
            updates = []
        updates.append(update)
        rec["updates"] = updates

    return _store.mutate_report(record_id, _mutate)
