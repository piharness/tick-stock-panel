"""告警触发记录存储 — JSONL 追加写 + 滚动清理。

职责:
  - 把每次触发的 AlertEvent 追加写入 data/user_data/alerts.jsonl
  - 提供查询 (按来源/类型过滤、时间倒序、限量)
  - 滚动清理: 保留近 N 天 + 上限 M 条 (取交集)

设计:
  - JSONL 每行一个 JSON 对象,便于增量追加和流式读取
  - 清理策略: 追加后按需 prune (按 ts 删旧),避免文件无限膨胀
  - 读时全量加载到内存过滤 (记录量受上限约束, 5000 条量级无压力)
"""
from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

logger = logging.getLogger(__name__)

# 保留策略
MAX_DAYS = 7
MAX_RECORDS = 5000
# 每隔多少次写入触发一次清理 (避免每次写都 prune)
PRUNE_EVERY = 20

_lock = threading.Lock()
_write_count = 0

# 离屏推送: 把「显式声明 notify 的维护类告警」推到外部 IM。只推 opt-in 事件, 理由见
# _maybe_dispatch 的注释 —— 监控规则/模拟盘成交已有各自的 webhook 路径, 这里再按
# severity 一刀切会二次推送。单线程池足够(维护告警低频), 网络慢/重试不阻塞写盘与 SSE。
_DISPATCH_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="alert-dispatch")
_dispatch_lock = threading.Lock()
_last_dispatch: dict[tuple, float] = {}
_DEDUP_WINDOW_S = 600


def _path(data_dir: Path) -> Path:
    p = data_dir / "user_data" / "alerts.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def append(data_dir: Path, event: dict) -> None:
    """追加一条触发记录。event 应含 ts(毫秒)、rule_id、source 等字段。"""
    line = json.dumps(event, ensure_ascii=False)
    with _lock:
        p = _path(data_dir)
        with p.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        global _write_count
        _write_count += 1
        if _write_count >= PRUNE_EVERY:
            _write_count = 0
            _prune_locked(p)
    _publish_events([event])
    _maybe_dispatch([event])


def append_many(data_dir: Path, events: list[dict]) -> None:
    """批量追加。"""
    if not events:
        return
    with _lock:
        p = _path(data_dir)
        with p.open("a", encoding="utf-8") as f:
            for ev in events:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        global _write_count
        _write_count += len(events)
        if _write_count >= PRUNE_EVERY:
            _write_count = 0
            _prune_locked(p)
    _publish_events(events)
    _maybe_dispatch(events)


def _publish_events(events: list[dict]) -> None:
    """落盘成功后广播到事件总线 (SSE 出口); 广播失败不影响落盘。"""
    try:
        from app.services.events import bus

        for ev in events:
            bus.publish("alert", ev, scope="read:analysis")
    except Exception:  # noqa: BLE001 — 事件通道绝不反噬主流程
        logger.debug("alert 事件广播失败 (忽略)", exc_info=True)


def _dedup_allow(ev: dict) -> bool:
    """同 (source, type, symbol) 在去重窗口内只放行一次, 防止补跑阶梯连续刷屏。"""
    now = time.time()
    key = (ev.get("source", ""), ev.get("type", ""), ev.get("symbol") or "")
    with _dispatch_lock:
        last = _last_dispatch.get(key)
        if last is not None and now - last < _DEDUP_WINDOW_S:
            return False
        _last_dispatch[key] = now
    return True


def _dispatch(events: list[dict]) -> None:
    """把 opt-in 的维护告警投递到已配置的 IM 渠道 (飞书/企业微信/自定义)。

    复用 preferences 里全局的 webhook 配置, 与模拟盘成交的投递口径一致: 渠道地址
    已配置即投递, 不走监控规则的 per-rule 勾选。失败静默, 绝不反噬写盘主流程。
    """
    try:
        from app import secrets_store
        from app.services import preferences, webhook_adapter

        feishu_url = preferences.get_feishu_webhook_url()
        feishu_secret = preferences.get_feishu_webhook_secret()
        wecom_url = preferences.get_wecom_webhook_url()
        custom_url = preferences.get_custom_webhook_url()
        custom_secret = secrets_store.get_custom_webhook_secret()
        if not any((feishu_url, wecom_url, custom_url)):
            return

        for ev in events:
            if not ev.get("notify") or not _dedup_allow(ev):
                continue
            title = f"TickFlow 维护告警 · {ev.get('source') or '维护'}"
            body = (ev.get("message") or "").strip() or json.dumps(ev, ensure_ascii=False)
            if feishu_url:
                webhook_adapter.send_feishu(feishu_url, title, body, feishu_secret)
            if wecom_url:
                webhook_adapter.send_wecom(wecom_url, title, body)
            if custom_url:
                webhook_adapter.send_custom(
                    custom_url, title, body, "maintenance_alert", ev, custom_secret)
    except Exception:  # noqa: BLE001 — 离屏推送绝不阻断落盘主流程
        logger.warning("维护告警离屏推送失败 (不影响落盘)", exc_info=True)


def _maybe_dispatch(events: list[dict]) -> None:
    """仅当存在 notify=True 的事件时才提交离屏推送 (在专用线程池异步执行)。

    为什么是显式 opt-in 而不是按 severity 一刀切: 监控规则 (source=ladder/strategy)
    与模拟盘成交已有 quote_service._maybe_send_webhook / _maybe_send_paper_webhook
    两条独立投递路径, 在这里再按 severity 分发会二次推送。notify 把「谁要离屏」钉在
    生产者那一侧, 与「采集/校验/自愈/回收」的登记表思路一致 —— 声明与执行分离。
    """
    if not any(ev.get("notify") for ev in events):
        return
    try:
        _DISPATCH_EXECUTOR.submit(_dispatch, list(events))
    except RuntimeError:  # 解释器关闭时 executor 已 shutdown
        pass


def list_recent(
    data_dir: Path,
    days: int = MAX_DAYS,
    limit: int = MAX_RECORDS,
    source: str | None = None,
    type: str | None = None,
) -> list[dict]:
    """读取近 N 天记录,按时间倒序,支持按 source/type 过滤。

    持锁读: prune/delete/clear 会整文件重写, 无锁读可能读到截断内容。
    """
    import time
    cutoff = (time.time() - days * 86400) * 1000  # 毫秒
    out: list[dict] = []
    p = _path(data_dir)
    if not p.exists():
        return []
    try:
        with _lock, p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                if ev.get("ts", 0) < cutoff:
                    continue
                if source and ev.get("source") != source:
                    continue
                if type and ev.get("type") != type:
                    continue
                out.append(ev)
    except Exception as e:
        logger.warning("alert_store read failed: %s", e)
        return []
    # 时间倒序 + 截断
    out.sort(key=lambda x: x.get("ts", 0), reverse=True)
    return out[:limit]


def clear(data_dir: Path) -> int:
    """清空全部记录,返回清除的条数。"""
    with _lock:
        p = _path(data_dir)
        if not p.exists():
            return 0
        count = 0
        try:
            with p.open("r", encoding="utf-8") as f:
                count = sum(1 for line in f if line.strip())
        except Exception:
            pass
        p.write_text("", encoding="utf-8")
        return count


def delete_one(data_dir: Path, ts: int) -> bool:
    """删除指定 ts 的单条记录,返回是否删除成功。

    JSONL 无主键, 用 ts(毫秒时间戳) 作为标识。
    若存在多条同 ts, 只删第一条。
    """
    with _lock:
        p = _path(data_dir)
        if not p.exists():
            return False
        kept: list[dict] = []
        deleted = False
        try:
            with p.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:
                        continue
                    if not deleted and ev.get("ts") == ts:
                        deleted = True
                        continue
                    kept.append(ev)
        except Exception as e:
            logger.warning("alert_store delete_one read failed: %s", e)
            return False
        if not deleted:
            return False
        try:
            with p.open("w", encoding="utf-8") as f:
                for ev in kept:
                    f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        except Exception as e:
            logger.warning("alert_store delete_one write failed: %s", e)
            return False
        return True


def count(data_dir: Path) -> int:
    """返回**可查询范围内**（近 MAX_DAYS 天）的记录数, 持锁读, 防与整文件重写并发。

    与 list_recent 同一 cutoff。只数文件行数会把「已过期、列表不再返回」的记录也
    算进去 —— `/monitor` 于是显示「角标 60 / 列表 0 条」, 读者以为还有东西没清掉。
    """
    p = _path(data_dir)
    if not p.exists():
        return 0
    cutoff = (time.time() - MAX_DAYS * 86400) * 1000
    try:
        with _lock, p.open("r", encoding="utf-8") as f:
            n = 0
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                if ev.get("ts", 0) >= cutoff:
                    n += 1
            return n
    except Exception:
        return 0


def delete_matching(data_dir: Path, **criteria) -> int:
    """删除字段全部等于 criteria 的记录, 返回删除条数。

    用途是「缺口已自愈 ⇒ 撤销当时的告警」: alerts.jsonl 是事件流, 追加之后没有任何
    机制会再碰它, 于是一条「今天没入库」的告警会在监控中心挂满 MAX_DAYS 天 —— 第二天
    数据补上了, 页面还在说未入库。可自愈的缺口 (pull_miss 这类) 必须在自愈时收回。

    比 delete_one 多的只是条件: 事件流没有主键, 而调用方知道的是 (source, type) 这层
    语义键, 不是 ts。**不匹配的键不参与比较** (只按给出的字段过滤)。
    """
    if not criteria:
        raise ValueError("delete_matching 需要至少一个条件, 否则等同 clear")
    with _lock:
        p = _path(data_dir)
        if not p.exists():
            return 0
        kept: list[dict] = []
        removed = 0
        try:
            with p.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:
                        continue
                    if all(ev.get(k) == v for k, v in criteria.items()):
                        removed += 1
                        continue
                    kept.append(ev)
        except Exception as e:
            logger.warning("alert_store delete_matching read failed: %s", e)
            return 0
        if not removed:
            return 0
        try:
            with p.open("w", encoding="utf-8") as f:
                for ev in kept:
                    f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        except Exception as e:
            logger.warning("alert_store delete_matching write failed: %s", e)
            return 0
        return removed


def _prune_locked(p: Path) -> None:
    """(调用方需持锁) 保留近 MAX_DAYS 天 + 上限 MAX_RECORDS 条。"""
    import time
    cutoff = (time.time() - MAX_DAYS * 86400) * 1000
    kept: list[dict] = []
    try:
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                if ev.get("ts", 0) >= cutoff:
                    kept.append(ev)
    except FileNotFoundError:
        return
    except Exception as e:
        logger.warning("alert_store prune read failed: %s", e)
        return
    # 上限截断 (保留最新的)
    if len(kept) > MAX_RECORDS:
        kept.sort(key=lambda x: x.get("ts", 0))
        kept = kept[-MAX_RECORDS:]
    # 重写文件
    try:
        with p.open("w", encoding="utf-8") as f:
            for ev in kept:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.warning("alert_store prune write failed: %s", e)
