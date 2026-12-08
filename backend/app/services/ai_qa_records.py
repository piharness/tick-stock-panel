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
